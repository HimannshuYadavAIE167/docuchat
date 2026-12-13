import io
import json
from datetime import datetime, timezone
from uuid import UUID
from celery import Celery
from docx import Document as DocxDocument
from app.core.config import settings
from app.db.session import SyncSessionLocal
from app.models.tables import Document, Chunk, IngestionJob
from app.services.storage import storage
from app.services.embeddings import embed_texts
from app.services.llm import complete_fast_sync
from app.workers.parsers.pdf import parse_pdf, PageBlock, PermanentDocumentError, clean_text
from app.workers.parsers.web import parse_web_bytes
from app.workers.chunking import chunk_blocks

def _celery_redis_url(url: str) -> str:
    if url.startswith("rediss://") and "ssl_cert_reqs" not in url:
        return f"{url}{'&' if '?' in url else '?'}ssl_cert_reqs=CERT_NONE"
    return url


_BROKER_URL = _celery_redis_url(settings.REDIS_URL)
celery_app = Celery("docuchat", broker=_BROKER_URL, backend=_BROKER_URL)


def _set_stage(db, job: IngestionJob, stage: str) -> None:
    job.stage = stage
    db.commit()


def _parse_non_pdf(file_type: str, raw: bytes) -> tuple[int, list[PageBlock]]:
    if file_type == "web":
        return parse_web_bytes(raw)
    if file_type == "docx":
        doc = DocxDocument(io.BytesIO(raw))
        paras = [clean_text(p.text) for p in doc.paragraphs if p.text.strip()]
        if not paras:
            raise PermanentDocumentError("This DOCX file contains no readable text.")
        return 1, [PageBlock(page_number=1, text=p, bbox=None) for p in paras]
    text = clean_text(raw.decode("utf-8", errors="replace"))
    if not text:
        raise PermanentDocumentError("This text file is empty.")
    return 1, [PageBlock(page_number=1, text=p, bbox=None) for p in text.split("\n\n") if p.strip()]


@celery_app.task(bind=True, max_retries=3)
def ingest_document_task(self, document_id_str: str) -> None:
    doc_id = UUID(document_id_str)
    with SyncSessionLocal() as db:
        doc = db.get(Document, doc_id)
        if not doc or doc.status == "DELETING":
            return

        job = IngestionJob(
            document_id=doc.id,
            stage="Reading",
            attempts=self.request.retries + 1,
            started_at=datetime.now(timezone.utc),
        )
        doc.status = "PROCESSING"
        doc.error_message = None
        db.add(job)
        db.commit()

        try:
            raw_bytes = storage.get_bytes(doc.storage_key)

            _set_stage(db, job, "Extracting text")
            if doc.file_type == "pdf":
                page_count, blocks, used_ocr = parse_pdf(raw_bytes)
                if used_ocr:
                    _set_stage(db, job, "Running OCR")
            else:
                page_count, blocks = _parse_non_pdf(doc.file_type, raw_bytes)

            _set_stage(db, job, "Splitting")
            chunks = chunk_blocks(blocks)

            _set_stage(db, job, "Creating embeddings")
            vectors: list[list[float]] = []
            batch_size = 64
            for i in range(0, len(chunks), batch_size):
                batch = [c.text for c in chunks[i : i + batch_size]]
                vectors.extend(embed_texts(batch))

            _set_stage(db, job, "Saving")
            db.query(Chunk).filter(Chunk.document_id == doc.id).delete()
            for ch, vec in zip(chunks, vectors):
                db.add(
                    Chunk(
                        document_id=doc.id,
                        workspace_id=doc.workspace_id,
                        text=ch.text,
                        page_number=ch.page_number,
                        position=ch.position,
                        bbox=ch.bbox,
                        token_count=ch.token_count,
                        embedding=vec,
                    )
                )
            doc.page_count = page_count

            _set_stage(db, job, "Summarizing")
            sample_text = "\n\n".join(c.text for c in chunks[:5])[:5000]
            raw_meta = complete_fast_sync(
                "Return strict JSON with keys 'summary' (2-3 sentences) and 'questions' (list of 3 short starter questions).",
                sample_text,
            )
            try:
                parsed = json.loads(raw_meta.strip("`json\n "))
                doc.summary = parsed.get("summary")
                doc.suggested_questions = parsed.get("questions", [])[:3]
            except Exception:
                doc.summary = None
                doc.suggested_questions = []

            doc.status = "READY"
            job.finished_at = datetime.now(timezone.utc)
            db.commit()

        except PermanentDocumentError as exc:
            doc.status = "FAILED"
            doc.error_message = str(exc)
            job.error = str(exc)
            job.finished_at = datetime.now(timezone.utc)
            db.commit()
        except Exception as exc:
            job.error = str(exc)
            if self.request.retries >= 2:
                doc.status = "FAILED"
                doc.error_message = "Temporary processing error after 3 attempts. Click Retry."
                job.finished_at = datetime.now(timezone.utc)
                db.commit()
            else:
                db.commit()
                raise self.retry(exc=exc, countdown=2 ** (self.request.retries + 1))