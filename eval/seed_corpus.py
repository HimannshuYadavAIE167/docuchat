import hashlib
import uuid
import pymupdf
from sqlalchemy import select
from app.db.session import AsyncSessionLocal, SyncSessionLocal, init_db
from app.models.tables import User, Workspace, Document
from app.services.storage import storage
from app.workers.ingest import ingest_document_task

EVAL_USER_EMAIL = "eval-runner@docuchat.local"
EVAL_WORKSPACE_NAME = "Eval Benchmark Workspace"


def _build_pdf(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        rect = pymupdf.Rect(50, 50, page.rect.width - 50, page.rect.height - 50)
        page.insert_textbox(rect, text, fontsize=11, fontname="helv")
    raw = doc.tobytes()
    doc.close()
    return raw


SAMPLE_DOCS: list[tuple[str, str, bytes]] = [
    (
        "acme_employee_handbook.pdf",
        "pdf",
        _build_pdf([
            (
                "ACME CORPORATION EMPLOYEE HANDBOOK - PAGE 1: WORK HOURS & REMOTE POLICY\n\n"
                "Core collaboration hours are 10:00 AM to 3:00 PM Eastern Time Monday through Friday. "
                "Full-time engineers may work remotely up to 3 days per week with manager approval. "
                "New hires complete a 90-day onboarding period before requesting international remote work."
            ),
            (
                "ACME CORPORATION EMPLOYEE HANDBOOK - PAGE 2: PAID TIME OFF & HOLIDAYS\n\n"
                "Full-time employees accrue 20 days of Paid Time Off (PTO) per calendar year, accrued at 1.67 days per month. "
                "Unused PTO up to 5 days rolls over into Q1 of the following year; any balance above 5 days expires on March 31. "
                "Parental leave provides 16 weeks of 100% paid leave for primary and secondary caregivers."
            ),
            (
                "ACME CORPORATION EMPLOYEE HANDBOOK - PAGE 3: EXPENSE & EQUIPMENT STIPEND\n\n"
                "Employees receive a one-time $1,200 home office hardware stipend upon hire and a $75 monthly internet allowance. "
                "Receipts over $50 must be submitted in Expensify within 30 days of purchase. "
                "Business-class flights are permitted only for international trips exceeding 8 hours of flight time."
            ),
        ]),
    ),
    (
        "cloudvault_msa_contract.pdf",
        "pdf",
        _build_pdf([
            (
                "MASTER SUBSCRIPTION AGREEMENT (MSA-2026-884) - PAGE 1: TERM & FEES\n\n"
                "This Agreement between CloudVault Inc. and Customer begins on the Effective Date for an Initial Term of 24 months. "
                "Annual subscription fees are $48,000 billed upfront, net 30 days from invoice date. "
                "Late payments accrue interest at 1.5% per month."
            ),
            (
                "MASTER SUBSCRIPTION AGREEMENT (MSA-2026-884) - PAGE 2: SLA & DATA RETENTION\n\n"
                "CloudVault guarantees 99.95% monthly uptime under Schedule B (SLA-9995). "
                "If uptime falls below 99.95%, Customer receives a 10% service credit for each 0.1% shortfall, capped at 30% of monthly fees. "
                "Customer data is encrypted at rest with AES-256 and in transit using TLS 1.3."
            ),
            (
                "MASTER SUBSCRIPTION AGREEMENT (MSA-2026-884) - PAGE 3: TERMINATION & LIABILITY\n\n"
                "Clause 9.2 (Termination for Convenience): Either party may terminate this Agreement upon 60 days prior written notice. "
                "Clause 9.3 (Termination for Cause): Either party may terminate immediately if a material breach remains uncured for 15 days. "
                "Clause 11.1 (Liability Cap): Aggregate liability is capped at 12 months of fees paid prior to the claim."
            ),
        ]),
    ),
    (
        "orion_architecture_spec.txt",
        "txt",
        (
            "ORION RAG ENGINE TECHNICAL SPECIFICATION v2.4\n\n"
            "Section 1 - Chunking & Embeddings: Documents are split into 400-token passages with a 50-token overlap. "
            "Dense vectors use 1536-dimensional embeddings indexed with HNSW (m=16, ef_construction=64) in pgvector.\n\n"
            "Section 2 - Hybrid Retrieval: Orion merges cosine similarity and PostgreSQL tsvector BM25-style rank via "
            "Reciprocal Rank Fusion (RRF) with constant k=60, retrieving top 15 candidates before listwise re-ranking to top 6.\n\n"
            "Section 3 - Guardrails: Queries scoring below relevance threshold 0.32 trigger immediate abstention without invoking the generator LLM."
        ).encode("utf-8"),
    ),
]


async def ensure_eval_workspace() -> uuid.UUID:
    await init_db()
    async with AsyncSessionLocal() as db:
        user = (await db.execute(select(User).where(User.email == EVAL_USER_EMAIL))).scalar_one_or_none()
        if not user:
            user = User(email=EVAL_USER_EMAIL, name="Eval Runner", auth_provider_id="eval:runner", plan="pro")
            db.add(user)
            await db.commit()
            await db.refresh(user)

        ws = (
            await db.execute(
                select(Workspace).where(Workspace.owner_id == user.id, Workspace.name == EVAL_WORKSPACE_NAME)
            )
        ).scalar_one_or_none()
        if not ws:
            ws = Workspace(owner_id=user.id, name=EVAL_WORKSPACE_NAME)
            db.add(ws)
            await db.commit()
            await db.refresh(ws)

        doc_ids_to_ingest: list[str] = []
        for filename, file_type, raw in SAMPLE_DOCS:
            content_hash = hashlib.sha256(raw).hexdigest()
            existing = (
                await db.execute(
                    select(Document).where(Document.workspace_id == ws.id, Document.content_hash == content_hash)
                )
            ).scalar_one_or_none()
            if existing and existing.status == "READY":
                continue

            if not existing:
                storage_key = f"workspaces/{ws.id}/{uuid.uuid4()}_{filename}"
                storage.put_bytes(storage_key, raw)
                existing = Document(
                    workspace_id=ws.id,
                    filename=filename,
                    file_type=file_type,
                    size_bytes=len(raw),
                    storage_key=storage_key,
                    content_hash=content_hash,
                    status="QUEUED",
                )
                db.add(existing)
                await db.commit()
                await db.refresh(existing)
            doc_ids_to_ingest.append(str(existing.id))

    # Run ingestion synchronously in-process so CLI benchmark works without needing a separate worker
    for did in doc_ids_to_ingest:
        ingest_document_task.run(did)

    with SyncSessionLocal() as sdb:
        failed = sdb.query(Document).filter(Document.workspace_id == ws.id, Document.status == "FAILED").all()
        if failed:
            raise RuntimeError(f"Seed ingestion failed: {[(d.filename, d.error_message) for d in failed]}")

    return ws.id