import hashlib
import hmac
import io
import os
import zipfile
from uuid import UUID
import redis.asyncio as aioredis
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.models.tables import Document, Workspace

redis_async = aioredis.from_url(settings.REDIS_URL, decode_responses=True)


class SecurityValidationError(Exception):
    def __init__(self, code: str, message: str, field: str | None = None) -> None:
        self.code = code
        self.message = message
        self.field = field
        super().__init__(message)


async def check_rate_limit(bucket_key: str, limit: int, window_seconds: int = 60) -> None:
    current = await redis_async.incr(bucket_key)
    if current == 1:
        await redis_async.expire(bucket_key, window_seconds)
    if current > limit:
        raise SecurityValidationError(
            code="RATE_LIMITED",
            message=f"Rate limit exceeded ({limit} requests per {window_seconds}s). Try again shortly.",
        )


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
    return f"{salt.hex()}:{dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, dk_hex = stored.split(":", 1)
        candidate = hash_password(password, bytes.fromhex(salt_hex)).split(":", 1)[1]
        return hmac.compare_digest(candidate, dk_hex)
    except Exception:
        return False


def validate_upload_content(filename: str, raw: bytes) -> str:
    max_bytes = settings.MAX_FILE_SIZE_MB * 1024 * 1024
    if len(raw) == 0:
        raise SecurityValidationError("EMPTY_FILE", "The uploaded file is empty.", "file")
    if len(raw) > max_bytes:
        raise SecurityValidationError("FILE_TOO_LARGE", f"File exceeds the {settings.MAX_FILE_SIZE_MB} MB limit.", "file")

    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == "pdf":
        if not raw.startswith(b"%PDF-"):
            raise SecurityValidationError("INVALID_FILE_CONTENT", "File content is not a valid PDF.", "file")
        return "pdf"

    if ext == "docx":
        if not zipfile.is_zipfile(io.BytesIO(raw)):
            raise SecurityValidationError("INVALID_FILE_CONTENT", "File content is not a valid DOCX archive.", "file")
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise SecurityValidationError("INVALID_FILE_CONTENT", "DOCX archive is missing document.xml.", "file")
        return "docx"

    if ext == "txt":
        if b"\x00" in raw[:4096]:
            raise SecurityValidationError("INVALID_FILE_CONTENT", "Binary content is not allowed in TXT files.", "file")
        return "txt"

    raise SecurityValidationError("UNSUPPORTED_FILE_TYPE", "Supported formats: PDF, DOCX, TXT.", "file")


async def enforce_storage_quota(db: AsyncSession, user_id: UUID, plan: str, incoming_bytes: int) -> None:
    total_used = (
        await db.execute(
            select(func.coalesce(func.sum(Document.size_bytes), 0))
            .join(Workspace, Document.workspace_id == Workspace.id)
            .where(Workspace.owner_id == user_id)
        )
    ).scalar_one()

    limit_mb = settings.STORAGE_LIMIT_MB_FREE if plan == "free" else settings.STORAGE_LIMIT_MB_FREE * 20
    if int(total_used) + incoming_bytes > limit_mb * 1024 * 1024:
        raise SecurityValidationError(
            code="STORAGE_QUOTA_EXCEEDED",
            message=f"Storage quota of {limit_mb} MB exceeded. Delete unused documents or upgrade your plan.",
        )