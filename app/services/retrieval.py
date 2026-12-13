import json
from uuid import UUID
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.tables import Chunk, Document
from app.services.embeddings import embed_query_cached
from app.services.llm import complete_fast_async


async def _rerank_candidates(query: str, candidates: list[dict], top_k: int) -> list[dict]:
    if len(candidates) <= 1:
        return candidates
    numbered = "\n".join(
        f"{idx}: [{c['filename']} p.{c['page_number']}] {c['text'][:350]}"
        for idx, c in enumerate(candidates)
    )
    raw = await complete_fast_async(
        "Rank passage indices by relevance to the query. Return ONLY a JSON array of integer indices, most relevant first.",
        f"Query: {query}\n\nPassages:\n{numbered}",
    )
    try:
        order = [int(i) for i in json.loads(raw.strip("`json\n ")) if 0 <= int(i) < len(candidates)]
        seen = set()
        reranked = []
        for idx in order:
            if idx not in seen:
                seen.add(idx)
                reranked.append(candidates[idx])
        for idx, item in enumerate(candidates):
            if idx not in seen:
                reranked.append(item)
        return reranked[:top_k]
    except Exception:
        return candidates[:top_k]


async def retrieve_chunks(
    db: AsyncSession,
    workspace_id: UUID,
    query: str,
    scope_document_ids: list[str] | None = None,
    limit: int = 6,
    use_hybrid: bool = True,
    use_reranker: bool = True,
) -> list[dict]:
    q_vec = embed_query_cached(query)
    vec_score = (1 - Chunk.embedding.cosine_distance(q_vec)).label("vec_score")

    base_filters = [
        Chunk.workspace_id == workspace_id,
        Document.workspace_id == workspace_id,
        Document.status == "READY",
    ]
    if scope_document_ids:
        base_filters.append(Chunk.document_id.in_([UUID(d) for d in scope_document_ids]))

    vec_stmt = (
        select(Chunk, Document.filename, Document.file_type, Document.storage_key, vec_score)
        .join(Document, Chunk.document_id == Document.id)
        .where(*base_filters)
        .order_by(vec_score.desc())
        .limit(20)
    )
    vec_rows = (await db.execute(vec_stmt)).all()

    merged: dict[UUID, dict] = {}
    rrf_k = 60.0

    for rank, (chunk, filename, file_type, storage_key, score) in enumerate(vec_rows, start=1):
        merged[chunk.id] = {
            "chunk_id": chunk.id,
            "document_id": chunk.document_id,
            "filename": filename,
            "file_type": file_type,
            "storage_key": storage_key,
            "page_number": chunk.page_number,
            "bbox": chunk.bbox,
            "text": chunk.text,
            "score": float(score),
            "rrf": 1.0 / (rrf_k + rank),
        }

    if use_hybrid:
        ts_query = func.plainto_tsquery("english", query)
        kw_rank = func.ts_rank_cd(Chunk.search_text, ts_query).label("kw_rank")
        kw_stmt = (
            select(Chunk, Document.filename, Document.file_type, Document.storage_key, vec_score, kw_rank)
            .join(Document, Chunk.document_id == Document.id)
            .where(*base_filters, Chunk.search_text.op("@@")(ts_query))
            .order_by(kw_rank.desc())
            .limit(20)
        )
        kw_rows = (await db.execute(kw_stmt)).all()
        for rank, (chunk, filename, file_type, storage_key, v_score, _) in enumerate(kw_rows, start=1):
            if chunk.id in merged:
                merged[chunk.id]["rrf"] += 1.0 / (rrf_k + rank)
            else:
                merged[chunk.id] = {
                    "chunk_id": chunk.id,
                    "document_id": chunk.document_id,
                    "filename": filename,
                    "file_type": file_type,
                    "storage_key": storage_key,
                    "page_number": chunk.page_number,
                    "bbox": chunk.bbox,
                    "text": chunk.text,
                    "score": float(v_score),
                    "rrf": 1.0 / (rrf_k + rank),
                }

    candidates = sorted(merged.values(), key=lambda x: x["rrf"], reverse=True)[:15]
    if use_reranker and candidates:
        return await _rerank_candidates(query, candidates, top_k=limit)
    return candidates[:limit]


async def retrieve_for_comparison(
    db: AsyncSession,
    workspace_id: UUID,
    query: str,
    scope_document_ids: list[str] | None = None,
    per_doc_limit: int = 3,
) -> list[dict]:
    doc_stmt = select(Document.id).where(Document.workspace_id == workspace_id, Document.status == "READY")
    if scope_document_ids:
        doc_stmt = doc_stmt.where(Document.id.in_([UUID(d) for d in scope_document_ids]))
    target_doc_ids = (await db.execute(doc_stmt.limit(5))).scalars().all()

    if len(target_doc_ids) <= 1:
        return await retrieve_chunks(db, workspace_id, query, scope_document_ids, limit=6)

    balanced: list[dict] = []
    for doc_id in target_doc_ids:
        hits = await retrieve_chunks(
            db,
            workspace_id,
            query,
            scope_document_ids=[str(doc_id)],
            limit=per_doc_limit,
            use_hybrid=True,
            use_reranker=False,
        )
        balanced.extend(hits)

    # Sort descending by vector score so the best score still drives the relevance gate
    balanced.sort(key=lambda x: x["score"], reverse=True)
    return balanced