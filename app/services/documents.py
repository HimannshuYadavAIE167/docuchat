import hashlib
import urllib.parse
import uuid
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.tables import Document, User
from app.services.storage import storage
from app.services.chat import verify_workspace_owner
from app.core.security import validate_upload_content, enforce_storage_quota, SecurityValidationError
from app.workers.parsers.web import fetch_web_url
from app.workers.parsers.pdf import PermanentDocumentError
from app.workers.ingest import ingest_document_task


async def create_uploaded_document(
    db: AsyncSession,
    user: User,
    workspace_id: UUID,
    filename: str,
    raw: bytes,
) -> Document:
    await verify_workspace_owner(db, workspace_id, user.id)
    file_type = validate_upload_content(filename, raw)
    await enforce_storage_quota(db, user.id, user.plan, len(raw))

    content_hash = hashlib.sha256(raw).hexdigest()
    dup = (
        await db.execute(
            select(Document).where(Document.workspace_id == workspace_id, Document.content_hash == content_hash)
        )
    ).scalar_one_or_none()
    if dup:
        raise SecurityValidationError("DUPLICATE_DOCUMENT", f"'{filename}' already exists in this workspace.", "file")

    storage_key = f"workspaces/{workspace_id}/{uuid.uuid4()}_{filename}"
    doc = Document(
        workspace_id=workspace_id,
        filename=filename,
        file_type=file_type,
        size_bytes=len(raw),
        storage_key=storage_key,
        content_hash=content_hash,
        status="UPLOADING",
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc)

    storage.put_bytes(storage_key, raw)
    doc.status = "QUEUED"
    await db.commit()
    ingest_document_task.delay(str(doc.id))
    return doc


async def create_web_document(db: AsyncSession, user: User, workspace_id: UUID, url: str) -> Document:
    await verify_workspace_owner(db, workspace_id, user.id)
    clean_url = url.strip()
    try:
        raw_html = fetch_web_url(clean_url)
    except PermanentDocumentError as exc:
        raise SecurityValidationError("INVALID_URL", str(exc), "url") from exc
    except Exception as exc:
        raise SecurityValidationError("FETCH_FAILED", f"Could not fetch URL: {exc}", "url") from exc

    await enforce_storage_quota(db, user.id, user.plan, len(raw_html))
    content_hash = hashlib.sha256(raw_html).hexdigest()
    dup = (
        await db.execute(
            select(Document).where(Document.workspace_id == workspace_id, Document.content_hash == content_hash)
        )
    ).scalar_one_or_none()
    if dup:
        raise SecurityValidationError("DUPLICATE_DOCUMENT", "This web page is already in your workspace.", "url")

    parsed = urllib.parse.urlparse(clean_url)
    display_name = f"{parsed.netloc}{parsed.path}".rstrip("/")[:120] or clean_url[:120]
    storage_key = f"workspaces/{workspace_id}/{uuid.uuid4()}.html"

    doc = Document(
        workspace_id=workspace_id,
        filename=display_name,
        file_type="web",
        size_bytes=len(raw_html),
        storage_key=storage_key,
        content_hash=content_hash,
        status="QUEUED",
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc)

    storage.put_bytes(storage_key, raw_html, content_type="text/html")
    ingest_document_task.delay(str(doc.id))
    return doc


async def delete_document_and_assets(db: AsyncSession, user: User, workspace_id: UUID, document_id: UUID) -> bool:
    await verify_workspace_owner(db, workspace_id, user.id)
    doc = (
        await db.execute(
            select(Document).where(Document.id == document_id, Document.workspace_id == workspace_id)
        )
    ).scalar_one_or_none()
    if not doc:
        return False

    storage_key = doc.storage_key
    doc.status = "DELETING"
    await db.commit()

    await db.delete(doc)
    await db.commit()
    storage.delete_prefix(storage_key)
    return True