import argparse
import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID
from app.core.config import settings
from app.db.session import AsyncSessionLocal, init_db
from app.services.retrieval import retrieve_chunks
from app.services.prompts import SYSTEM_GROUNDED_PROMPT, build_context_prompt
from app.services.llm import complete_fast_async
from eval.seed_corpus import ensure_eval_workspace


async def _call_with_backoff(coro_fn, max_attempts: int = 4):
    for attempt in range(max_attempts):
        try:
            return await coro_fn()
        except Exception as exc:
            if "429" in str(exc) and attempt < max_attempts - 1:
                wait_s = 6 * (attempt + 1)
                print(f"  [rate-limit] sleeping {wait_s}s before retry...")
                await asyncio.sleep(wait_s)
            else:
                raise


async def run_benchmark(
    workspace_id: UUID,
    dataset_path: Path,
    use_hybrid: bool = True,
    use_reranker: bool = True,
    delay_seconds: float = 1.0,
) -> dict:
    await init_db()
    cases = json.loads(dataset_path.read_text(encoding="utf-8"))
    total = len(cases)

    answerable_total = 0
    retrieval_hits = 0
    citation_hits = 0
    unanswerable_total = 0
    abstention_hits = 0
    correct_answers = 0
    details = []

    async with AsyncSessionLocal() as db:
        for idx, case in enumerate(cases, start=1):
            q = case["question"]
            expected_doc = case.get("expected_filename")
            expected_page = case.get("expected_page")
            expected_answer = case["expected_answer"]
            unanswerable = bool(case.get("unanswerable", False))

            passages = await _call_with_backoff(
                lambda: retrieve_chunks(
                    db,
                    workspace_id,
                    q,
                    limit=6,
                    use_hybrid=use_hybrid,
                    use_reranker=use_reranker,
                )
            )
            top_score = passages[0]["score"] if passages else 0.0
            triggered_no_answer = not passages or top_score < settings.RELEVANCE_THRESHOLD

            if unanswerable:
                unanswerable_total += 1
                abstained_ok = triggered_no_answer
                if not triggered_no_answer:
                    ans = await _call_with_backoff(
                        lambda: complete_fast_async(SYSTEM_GROUNDED_PROMPT, build_context_prompt(passages, q))
                    )
                    abstained_ok = "not found in your documents" in ans.lower()
                else:
                    ans = "Not found in your documents."

                abstention_hits += int(abstained_ok)
                correct_answers += int(abstained_ok)
                details.append(
                    {
                        "index": idx,
                        "question": q,
                        "type": "unanswerable",
                        "abstained_ok": abstained_ok,
                        "top_score": round(top_score, 4),
                    }
                )
            else:
                answerable_total += 1
                matching_ranks = [
                    rank
                    for rank, p in enumerate(passages, start=1)
                    if p["filename"] == expected_doc and (expected_page is None or p["page_number"] == expected_page)
                ]
                r_hit = len(matching_ranks) > 0
                retrieval_hits += int(r_hit)

                if triggered_no_answer:
                    ans = "Not found in your documents."
                    c_hit = False
                    grounded_ok = False
                else:
                    ans = await _call_with_backoff(
                        lambda: complete_fast_async(SYSTEM_GROUNDED_PROMPT, build_context_prompt(passages, q))
                    )
                    cited_nums = {int(m) for m in re.findall(r"\[(\d+)\]", ans)}
                    c_hit = bool(cited_nums.intersection(matching_ranks))

                    judge = await _call_with_backoff(
                        lambda: complete_fast_async(
                            "Reply ONLY 'YES' if the candidate answer accurately states the expected answer without contradicting it, otherwise 'NO'.",
                            f"Question: {q}\nExpected Answer: {expected_answer}\nCandidate Answer: {ans}",
                        )
                    )
                    grounded_ok = judge.upper().startswith("YES")

                citation_hits += int(c_hit)
                correct_answers += int(grounded_ok)
                details.append(
                    {
                        "index": idx,
                        "question": q,
                        "type": "answerable",
                        "retrieval_hit": r_hit,
                        "citation_hit": c_hit,
                        "grounded_ok": grounded_ok,
                        "top_score": round(top_score, 4),
                        "answer": ans,
                    }
                )

            print(f"[{idx}/{total}] {'PASS' if details[-1].get('grounded_ok', details[-1].get('abstained_ok')) else 'FAIL'} | {q}")
            if delay_seconds > 0 and idx < total:
                await asyncio.sleep(delay_seconds)

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "workspace_id": str(workspace_id),
        "config": {
            "use_hybrid": use_hybrid,
            "use_reranker": use_reranker,
            "relevance_threshold": settings.RELEVANCE_THRESHOLD,
            "embedding_model": settings.EMBEDDING_MODEL,
            "llm_model": settings.STRONG_LLM_MODEL,
        },
        "metrics": {
            "total_cases": total,
            "retrieval_hit_rate": round(retrieval_hits / max(1, answerable_total), 4),
            "citation_accuracy": round(citation_hits / max(1, answerable_total), 4),
            "abstention_accuracy": round(abstention_hits / max(1, unanswerable_total), 4),
            "overall_accuracy": round(correct_answers / max(1, total), 4),
        },
        "cases": details,
    }

    out_dir = Path("eval/reports")
    out_dir.mkdir(parents=True, exist_ok=True)
    mode_tag = f"{'hybrid' if use_hybrid else 'vector'}_{'rerank' if use_reranker else 'norerank'}"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    report_file = out_dir / f"report_{mode_tag}_{stamp}.json"
    report_file.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("\n=== BENCHMARK SUMMARY ===")
    print(json.dumps(report["metrics"], indent=2))
    print(f"Saved report -> {report_file}")
    return report


async def _main() -> None:
    parser = argparse.ArgumentParser(description="DocuChat Retrieval & Groundedness Evaluation Runner")
    parser.add_argument("--workspace-id", type=str, default="", help="Existing workspace UUID (omit to auto-seed benchmark workspace)")
    parser.add_argument("--dataset", type=str, default="eval/datasets/sample_eval.json", help="Path to evaluation JSON dataset")
    parser.add_argument("--no-hybrid", action="store_true", help="Disable tsvector keyword hybrid search")
    parser.add_argument("--no-rerank", action="store_true", help="Disable LLM listwise re-ranking")
    parser.add_argument("--delay", type=float, default=1.0, help="Seconds to pause between cases (rate-limit safety)")
    args = parser.parse_args()

    ws_id = UUID(args.workspace_id) if args.workspace_id else await ensure_eval_workspace()
    await run_benchmark(
        workspace_id=ws_id,
        dataset_path=Path(args.dataset),
        use_hybrid=not args.no_hybrid,
        use_reranker=not args.no_rerank,
        delay_seconds=args.delay,
    )


if __name__ == "__main__":
    asyncio.run(_main())