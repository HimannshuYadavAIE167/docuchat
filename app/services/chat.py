import re
import time
from typing import AsyncGenerator
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.models.tables import Workspace, Chat, Message, Citation, User
from app.services.retrieval import retrieve_chunks, retrieve_for_comparison
from app.services.prompts import SYSTEM_GROUNDED_PROMPT, SYSTEM_COMPARE_PROMPT, REWRITE_PROMPT, build_context_prompt
from app.services.llm import complete_fast_async, stream_answer
from app.services.usage import get_or_create_daily_usage, get_daily_message_limit


async def verify_workspace_owner(db: AsyncSession, workspace_id: UUID, user_id: UUID) -> Workspace:
    ws = (
        await db.execute(
            select(Workspace).where(Workspace.id == workspace_id, Workspace.owner_id == user_id)
        )
    ).scalar_one_or_none()
    if not ws:
        raise PermissionError("Workspace not found or access denied.")
    return ws


async def stream_chat_turn(
    db: AsyncSession,
    user: User,
    workspace_id: UUID,
    chat_id: UUID,
    question: str = "",
    scope_document_ids: list[str] | None = None,
    stop_flag: dict | None = None,
    regenerate_message_id: UUID | None = None,
    compare_mode: bool = False,
) -> AsyncGenerator[dict, None]:
    t0 = time.perf_counter()
    await verify_workspace_owner(db, workspace_id, user.id)

    usage = await get_or_create_daily_usage(db, user.id)
    if usage.messages_count >= get_daily_message_limit(user):
        yield {"type": "error", "message": "Daily message limit reached for your plan."}
        return

    if regenerate_message_id:
        asst_msg = await db.get(Message, regenerate_message_id)
        if not asst_msg or asst_msg.chat_id != chat_id or asst_msg.role != "assistant":
            yield {"type": "error", "message": "Assistant message not found."}
            return

        user_msg = (
            await db.execute(
                select(Message)
                .where(
                    Message.chat_id == chat_id,
                    Message.role == "user",
                    Message.created_at <= asst_msg.created_at,
                )
                .order_by(Message.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if not user_msg:
            yield {"type": "error", "message": "Original user prompt not found."}
            return

        question = user_msg.content
        if scope_document_ids is None:
            scope_document_ids = user_msg.scope_document_ids

        prior_msgs = (
            await db.execute(
                select(Message)
                .where(
                    Message.chat_id == chat_id,
                    Message.created_at <= user_msg.created_at,
                    Message.id.notin_([user_msg.id, asst_msg.id]),
                )
                .order_by(Message.created_at.asc())
            )
        ).scalars().all()

        old_cits = (await db.execute(select(Citation).where(Citation.message_id == asst_msg.id))).scalars().all()
        for oc in old_cits:
            await db.delete(oc)

        asst_msg.content = ""
        asst_msg.status = "PENDING"
        asst_msg.rewritten_query = None
        asst_msg.input_tokens = 0
        asst_msg.output_tokens = 0
        asst_msg.latency_ms = None
        asst_msg.scope_document_ids = scope_document_ids
        await db.commit()
    else:
        prior_msgs = (
            await db.execute(
                select(Message).where(Message.chat_id == chat_id).order_by(Message.created_at.asc())
            )
        ).scalars().all()

        user_msg = Message(
            chat_id=chat_id,
            role="user",
            content=question,
            status="COMPLETE",
            scope_document_ids=scope_document_ids,
        )
        asst_msg = Message(
            chat_id=chat_id,
            role="assistant",
            content="",
            status="PENDING",
            scope_document_ids=scope_document_ids,
        )
        db.add_all([user_msg, asst_msg])

        chat = await db.get(Chat, chat_id)
        if chat and not prior_msgs:
            chat.title = question[:60]
        await db.commit()

    search_query = question
    if prior_msgs:
        recent_history = "\n".join(f"{m.role}: {m.content[:300]}" for m in prior_msgs[-4:])
        search_query = await complete_fast_async(
            REWRITE_PROMPT,
            f"History:\n{recent_history}\n\nFollow-up: {question}",
        )
        asst_msg.rewritten_query = search_query

    asst_msg.status = "RETRIEVING"
    await db.commit()
    yield {"type": "status", "status": "RETRIEVING"}

    if compare_mode:
        passages = await retrieve_for_comparison(db, workspace_id, search_query, scope_document_ids, per_doc_limit=3)
    else:
        passages = await retrieve_chunks(db, workspace_id, search_query, scope_document_ids, limit=6)

    if not passages or passages[0]["score"] < settings.RELEVANCE_THRESHOLD:
        fallback = "Not found in your documents."
        asst_msg.content = fallback
        asst_msg.status = "NO_ANSWER"
        asst_msg.latency_ms = int((time.perf_counter() - t0) * 1000)
        usage.messages_count += 1
        await db.commit()
        yield {"type": "complete", "message_id": str(asst_msg.id), "content": fallback, "citations": []}
        return

    asst_msg.status = "GENERATING"
    await db.commit()
    yield {"type": "status", "status": "GENERATING"}

    history_payload = [{"role": m.role, "content": m.content} for m in prior_msgs[-4:] if m.content]
    history_payload.append({"role": "user", "content": build_context_prompt(passages, question)})
    active_sys_prompt = SYSTEM_COMPARE_PROMPT if compare_mode else SYSTEM_GROUNDED_PROMPT

    full_text = ""
    in_tok = 0
    out_tok = 0
    stopped = False

    try:
        async for event in stream_answer(active_sys_prompt, history_payload):
            if stop_flag and stop_flag.get("stop"):
                stopped = True
                break
            if event["type"] == "token":
                full_text += event["text"]
                yield {"type": "token", "text": event["text"]}
            elif event["type"] == "usage":
                in_tok = event["input_tokens"]
                out_tok = event["output_tokens"]
    except Exception as exc:
        asst_msg.content = full_text
        asst_msg.status = "ERROR"
        await db.commit()
        yield {"type": "error", "message": f"Generation failed: {exc}"}
        return

    cited_indices = sorted({int(m) for m in re.findall(r"\[(\d+)\]", full_text) if 1 <= int(m) <= len(passages)})
    saved_citations = []
    for rank, idx in enumerate(cited_indices, start=1):
        p = passages[idx - 1]
        source_label = f"{p['filename']}, p.{p['page_number']}"
        cit = Citation(
            message_id=asst_msg.id,
            chunk_id=p["chunk_id"],
            rank=rank,
            score=p["score"],
            snapshot_text=p["text"],
            snapshot_source=source_label,
        )
        db.add(cit)
        saved_citations.append(
            {
                "rank": rank,
                "label": source_label,
                "file_type": p["file_type"],
                "storage_key": p["storage_key"],
                "page_number": p["page_number"],
                "bbox": p["bbox"],
                "snapshot_text": p["text"],
            }
        )

    asst_msg.content = full_text
    asst_msg.status = "STOPPED" if stopped else "COMPLETE"
    asst_msg.input_tokens = in_tok
    asst_msg.output_tokens = out_tok
    asst_msg.latency_ms = int((time.perf_counter() - t0) * 1000)

    usage.messages_count += 1
    usage.tokens_used += in_tok + out_tok
    await db.commit()

    yield {
        "type": "complete",
        "message_id": str(asst_msg.id),
        "content": full_text,
        "citations": saved_citations,
    }