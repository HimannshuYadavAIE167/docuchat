from pathlib import Path
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from app.db.session import sync_engine


def run_controlled_migrations() -> None:
    with sync_engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

    root = Path(__file__).resolve().parents[2]
    alembic_cfg = Config(str(root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(root / "alembic"))
    command.upgrade(alembic_cfg, "head")
    print("Database migrations completed cleanly (head).")


if __name__ == "__main__":
    run_controlled_migrations()