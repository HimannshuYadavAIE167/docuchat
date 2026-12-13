import asyncio
import json
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from app.db.session import AsyncSessionLocal, init_db
from app.models.tables import Feedback, Message


async def export_thumbs_down(output_path: Path) -> int:
    await init_db()
    async with AsyncSessionLocal() as db:
        fb_rows = (
            await db.execute(select(Feedback).where(Feedback.rating == -1).order_by(Feedback.created_at.desc()))
        ).scalars().all()

        candidates = []
        for fb in fb_rows:
            asst_msg = (
                await db.execute(
                    select(Message).options(selectinload(Message.citations)).where(Message.id == fb.message_id)
                )
            ).scalar_one_or_none()
            if not asst_msg:
                continue

            user_msg = (
                await db.execute(
                    select(Message)
                    .where(
                        Message.chat_id == asst_msg.chat_id,
                        Message.role == "user",
                        Message.created_at <= asst_msg.created_at,
                    )
                    .order_by(Message.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            candidates.append(
                {
                    "feedback_id": str(fb.id),
                    "question": user_msg.content if user_msg else "",
                    "rewritten_query": asst_msg.rewritten_query,
                    "model_answer": asst_msg.content,
                    "user_comment": fb.comment,
                    "retrieved_sources": [c.snapshot_source for c in asst_msg.citations],
                    "expected_filename": "TODO_FILL_FILENAME",
                    "expected_page": 1,
                    "expected_answer": "TODO_FILL_EXPECTED_ANSWER",
                }
            )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(candidates, indent=2), encoding="utf-8")
    print(f"Exported {len(candidates)} thumbs-down candidate(s) -> {output_path}")
    return len(candidates)


if __name__ == "__main__":
    asyncio.run(export_thumbs_down(Path("eval/datasets/thumbs_down_candidates.json")))