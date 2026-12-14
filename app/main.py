from contextlib import asynccontextmanager
from fastapi import FastAPI
from nicegui import ui
from app.core.config import settings
from app.db.session import init_db
from app.api.routers.routes import router as api_v1_router
from app.ui.pages.auth import google_oauth_callback
import app.ui.pages.landing  # noqa: F401
import app.ui.pages.workspaces  # noqa: F401
import app.ui.pages.workspace_chat  # noqa: F401
import app.ui.pages.settings  # noqa: F401
import app.ui.pages.shared  # noqa: F401


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    await init_db()
    yield


fastapi_app = FastAPI(title="DocuChat", lifespan=lifespan)
fastapi_app.include_router(api_v1_router)
fastapi_app.add_api_route("/auth/google/callback", google_oauth_callback, methods=["GET"])


@fastapi_app.api_route("/health", methods=["GET", "HEAD"])
async def health() -> dict[str, str]:
    from sqlalchemy import text
    from app.db.session import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        await db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}


ui.run_with(
    fastapi_app,
    title="DocuChat",
    storage_secret=settings.APP_SECRET_KEY,
)

if __name__ in {"__main__", "__mp_main__"}:
    import uvicorn
    uvicorn.run("app.main:fastapi_app", host="0.0.0.0", port=8080, reload=False)