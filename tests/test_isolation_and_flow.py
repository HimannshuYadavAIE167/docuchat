import uuid
from unittest.mock import patch
import pymupdf
import pytest
from app.db.session import AsyncSessionLocal, init_db
from app.models.tables import User, Workspace, Document, Chunk, Chat, Message, Citation
from app.services.chat import verify_workspace_owner, stream_chat_turn
from app.services.documents import create_uploaded_document, delete_document_and_assets
from app.services.retrieval import retrieve_chunks
from app.core.security import validate_upload_content, SecurityValidationError
from app.workers.ingest import ingest_document_task
from app.core.config import settings


def _make_sample_pdf(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox(pymupdf.Rect(50, 50, 500, 750), text, fontsize=11, fontname="helv")
    raw = doc.tobytes()
    doc.close()
    return raw


@pytest.mark.asyncio
async def test_workspace_isolation_and_citation_snapshot():
    await init_db()
    tag = uuid.uuid4().hex[:8]
    async with AsyncSessionLocal() as db:
        user_a = User(email=f"alice_{tag}@test.local", name="Alice", auth_provider_id=f"test:alice:{tag}")
        user_b = User(email=f"bob_{tag}@test.local", name="Bob", auth_provider_id=f"test:bob:{tag}")
        db.add_all([user_a, user_b])
        await db.flush()

        ws_a = Workspace(owner_id=user_a.id, name="Alice Private")
        ws_b = Workspace(owner_id=user_b.id, name="Bob Private")
        db.add_all([ws_a, ws_b])
        await db.flush()

        with pytest.raises(PermissionError):
            await verify_workspace_owner(db, ws_a.id, user_b.id)

        doc_a = Document(
            workspace_id=ws_a.id,
            filename="secret_contract.pdf",
            file_type="pdf",
            size_bytes=1024,
            storage_key=f"workspaces/test/{tag}_secret.pdf",
            content_hash=f"hash_{tag}",
            status="READY",
            page_count=1,
        )
        db.add(doc_a)
        await db.flush()

        zero_vec = [0.0] * settings.EMBEDDING_DIM
        zero_vec[0] = 1.0
        chunk_a = Chunk(
            document_id=doc_a.id,
            workspace_id=ws_a.id,
            text="Termination notice period is 60 days.",
            page_number=1,
            position=0,
            token_count=8,
            embedding=zero_vec,
        )
        db.add(chunk_a)
        await db.flush()

        with patch("app.services.retrieval.embed_query_cached", return_value=zero_vec):
            bob_hits = await retrieve_chunks(db, ws_b.id, "termination notice", use_hybrid=False, use_reranker=False)
        assert bob_hits == []

        chat_a = Chat(workspace_id=ws_a.id, user_id=user_a.id, title="Contract Q&A")
        db.add(chat_a)
        await db.flush()

        msg = Message(chat_id=chat_a.id, role="assistant", content="It is 60 days [1].", status="COMPLETE")
        db.add(msg)
        await db.flush()

        cit = Citation(
            message_id=msg.id,
            chunk_id=chunk_a.id,
            rank=1,
            score=0.95,
            snapshot_text=chunk_a.text,
            snapshot_source="secret_contract.pdf, p.1",
        )
        db.add(cit)
        await db.commit()

        await db.delete(doc_a)
        await db.commit()
        await db.refresh(cit)

        assert cit.chunk_id is None
        assert cit.snapshot_text == "Termination notice period is 60 days."


@pytest.mark.asyncio
async def test_mvp_end_to_end_two_pdfs_citations_fallback_and_delete():
    await init_db()
    tag = uuid.uuid4().hex[:8]

    vec_alpha = [0.0] * settings.EMBEDDING_DIM
    vec_alpha[0] = 1.0
    vec_beta = [0.0] * settings.EMBEDDING_DIM
    vec_beta[1] = 1.0
    vec_unrelated = [0.0] * settings.EMBEDDING_DIM
    vec_unrelated[2] = 1.0

    def fake_embed_texts(texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            if "Alpha" in t or "alpha" in t:
                out.append(vec_alpha)
            elif "Beta" in t or "beta" in t:
                out.append(vec_beta)
            else:
                out.append(vec_unrelated)
        return out

    async def fake_stream_answer(system_prompt: str, messages: list[dict[str, str]]):
        yield {"type": "token", "text": "Project Alpha launches on October 15 [1]."}
        yield {"type": "usage", "input_tokens": 50, "output_tokens": 12}

    pdf_one = _make_sample_pdf(f"Project Alpha ({tag}) launches on October 15 with budget $50,000.")
    pdf_two = _make_sample_pdf(f"Project Beta ({tag}) handles regional warehouse logistics.")

    async with AsyncSessionLocal() as db:
        user = User(email=f"mvp_{tag}@test.local", name="MVP User", auth_provider_id=f"test:mvp:{tag}")
        db.add(user)
        await db.flush()

        ws = Workspace(owner_id=user.id, name="MVP Verification")
        db.add(ws)
        await db.commit()
        await db.refresh(ws)

        with patch("app.services.documents.ingest_document_task.delay"):
            doc1 = await create_uploaded_document(db, user, ws.id, "alpha_plan.pdf", pdf_one)
            doc2 = await create_uploaded_document(db, user, ws.id, "beta_ops.pdf", pdf_two)

    with (
        patch("app.workers.ingest.embed_texts", side_effect=fake_embed_texts),
        patch(
            "app.workers.ingest.complete_fast_sync",
            return_value='{"summary": "Summary text.", "questions": ["When does Alpha launch?"]}',
        ),
    ):
        ingest_document_task.run(str(doc1.id))
        ingest_document_task.run(str(doc2.id))

    async with AsyncSessionLocal() as db:
        refreshed_1 = await db.get(Document, doc1.id)
        refreshed_2 = await db.get(Document, doc2.id)
        assert refreshed_1.status == "READY"
        assert refreshed_2.status == "READY"

        chat = Chat(workspace_id=ws.id, user_id=user.id, title="Launch Check")
        db.add(chat)
        await db.commit()
        await db.refresh(chat)

        # 1. Grounded question returns streamed answer + working citation
        events_ok = []
        with (
            patch("app.services.retrieval.embed_query_cached", return_value=vec_alpha),
            patch("app.services.retrieval._rerank_candidates", side_effect=lambda q, c, top_k: c[:top_k]),
            patch("app.services.chat.stream_answer", side_effect=fake_stream_answer),
        ):
            async for ev in stream_chat_turn(db, user, ws.id, chat.id, "When does Project Alpha launch?"):
                events_ok.append(ev)

        complete_ev = [e for e in events_ok if e["type"] == "complete"][0]
        assert "October 15" in complete_ev["content"]
        assert len(complete_ev["citations"]) == 1
        assert complete_ev["citations"][0]["label"] == "alpha_plan.pdf, p.1"

        # 2. Unanswerable question triggers relevance gate -> "Not found in your documents."
        events_miss = []
        with (
            patch("app.services.retrieval.embed_query_cached", return_value=vec_unrelated),
            patch("app.services.retrieval._rerank_candidates", side_effect=lambda q, c, top_k: c[:top_k]),
        ):
            async for ev in stream_chat_turn(db, user, ws.id, chat.id, "What is the capital of Mars?"):
                events_miss.append(ev)

        miss_ev = [e for e in events_miss if e["type"] == "complete"][0]
        assert miss_ev["content"] == "Not found in your documents."
        assert miss_ev["citations"] == []

        # 3. Deleting doc1 removes its chunks immediately from retrieval
        deleted = await delete_document_and_assets(db, user, ws.id, doc1.id)
        assert deleted is True

        with patch("app.services.retrieval.embed_query_cached", return_value=vec_alpha):
            after_delete_hits = await retrieve_chunks(db, ws.id, "Alpha", use_hybrid=False, use_reranker=False)
        assert after_delete_hits == []


def test_upload_magic_byte_validation():
    with pytest.raises(SecurityValidationError) as exc_info:
        validate_upload_content("fake.pdf", b"not-a-real-pdf-header")
    assert exc_info.value.code == "INVALID_FILE_CONTENT"