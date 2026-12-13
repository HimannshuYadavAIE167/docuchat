from datetime import date
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.models.tables import UsageRecord, User


async def get_or_create_daily_usage(db: AsyncSession, user_id: UUID) -> UsageRecord:
    today = date.today()
    usage = (
        await db.execute(select(UsageRecord).where(UsageRecord.user_id == user_id, UsageRecord.day == today))
    ).scalar_one_or_none()
    if not usage:
        usage = UsageRecord(user_id=user_id, day=today, messages_count=0, tokens_used=0, storage_bytes=0)
        db.add(usage)
        await db.flush()
    return usage


def get_daily_message_limit(user: User) -> int:
    return settings.DAILY_MESSAGE_LIMIT_FREE if user.plan == "free" else settings.DAILY_MESSAGE_LIMIT_FREE * 20