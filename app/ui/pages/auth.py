import urllib.parse
from uuid import UUID
import httpx
from fastapi import Request
from fastapi.responses import RedirectResponse
from nicegui import ui, app
from sqlalchemy import select
from app.core.config import settings
from app.db.session import AsyncSessionLocal
from app.models.tables import User
from app.core.security import hash_password, verify_password, redis_async


async def get_current_user(db) -> User | None:
    uid = app.storage.user.get("user_id")
    if not uid:
        return None
    try:
        return await db.get(User, UUID(uid))
    except Exception:
        app.storage.user.clear()
        return None


async def require_user(db) -> User | None:
    user = await get_current_user(db)
    if not user:
        ui.navigate.to("/auth")
        return None
    return user


@ui.page("/auth")
async def auth_page() -> None:
    async with AsyncSessionLocal() as db:
        if await get_current_user(db):
            ui.navigate.to("/workspaces")
            return

    with ui.column().classes("max-w-md mx-auto mt-16 p-6 gap-4"):
        ui.label("DocuChat").classes("text-2xl font-bold text-center w-full")
        ui.label("Sign in to access your grounded document workspaces.").classes("text-sm text-gray-500 text-center w-full")

        with ui.card().classes("w-full p-6 gap-4"):
            with ui.tabs().classes("w-full") as tabs:
                login_tab = ui.tab("Sign in")
                signup_tab = ui.tab("Create account")

            with ui.tab_panels(tabs, value=login_tab).classes("w-full"):
                with ui.tab_panel(login_tab).classes("p-0 pt-3 gap-3"):
                    in_email = ui.input("Email").classes("w-full")
                    in_pass = ui.input("Password", password=True, password_toggle_button=True).classes("w-full")

                    async def do_login() -> None:
                        email = (in_email.value or "").strip().lower()
                        pw = in_pass.value or ""
                        if not email or not pw:
                            ui.notify("Enter both email and password.", type="warning")
                            return
                        cred = await redis_async.get(f"auth:local:{email}")
                        if not cred or not verify_password(pw, cred):
                            ui.notify("Invalid email or password.", type="negative")
                            return
                        async with AsyncSessionLocal() as db:
                            user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
                            if not user:
                                user = User(email=email, name=email.split("@")[0], auth_provider_id=f"email:{email}")
                                db.add(user)
                                await db.commit()
                                await db.refresh(user)
                        app.storage.user["user_id"] = str(user.id)
                        ui.navigate.to("/workspaces")

                    ui.button("Sign in", on_click=do_login).props("color=primary").classes("w-full mt-2")

                with ui.tab_panel(signup_tab).classes("p-0 pt-3 gap-3"):
                    up_name = ui.input("Full name").classes("w-full")
                    up_email = ui.input("Email").classes("w-full")
                    up_pass = ui.input("Password (min 8 chars)", password=True, password_toggle_button=True).classes("w-full")

                    async def do_signup() -> None:
                        name = (up_name.value or "").strip()
                        email = (up_email.value or "").strip().lower()
                        pw = up_pass.value or ""
                        if not email or len(pw) < 8:
                            ui.notify("Provide a valid email and an 8+ character password.", type="warning")
                            return
                        async with AsyncSessionLocal() as db:
                            existing = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
                            if existing:
                                ui.notify("An account with this email already exists.", type="negative")
                                return
                            await redis_async.set(f"auth:local:{email}", hash_password(pw))
                            user = User(
                                email=email,
                                name=name or email.split("@")[0],
                                auth_provider_id=f"email:{email}",
                            )
                            db.add(user)
                            await db.commit()
                            await db.refresh(user)
                        app.storage.user["user_id"] = str(user.id)
                        ui.navigate.to("/workspaces")

                    ui.button("Create account", on_click=do_signup).props("color=primary").classes("w-full mt-2")

            if settings.GOOGLE_CLIENT_ID:
                ui.separator()
                params = urllib.parse.urlencode(
                    {
                        "client_id": settings.GOOGLE_CLIENT_ID,
                        "redirect_uri": f"{settings.APP_BASE_URL}/auth/google/callback",
                        "response_type": "code",
                        "scope": "openid email profile",
                        "prompt": "select_account",
                    }
                )
                ui.button(
                    "Continue with Google",
                    icon="login",
                    on_click=lambda: ui.navigate.to(f"https://accounts.google.com/o/oauth2/v2/auth?{params}"),
                ).props("outline").classes("w-full")


async def google_oauth_callback(request: Request) -> RedirectResponse:
    code = request.query_params.get("code")
    if not code or not settings.GOOGLE_CLIENT_ID:
        return RedirectResponse("/auth")

    async with httpx.AsyncClient(timeout=15.0) as client:
        token_resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": settings.GOOGLE_CLIENT_SECRET,
                "redirect_uri": f"{settings.APP_BASE_URL}/auth/google/callback",
                "grant_type": "authorization_code",
            },
        )
        access_token = token_resp.json().get("access_token")
        if not access_token:
            return RedirectResponse("/auth")

        userinfo = (
            await client.get(
                "https://www.googleapis.com/oauth2/v3/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        ).json()

    sub = f"google:{userinfo['sub']}"
    email = userinfo["email"].lower()
    name = userinfo.get("name") or email.split("@")[0]

    async with AsyncSessionLocal() as db:
        user = (await db.execute(select(User).where(User.auth_provider_id == sub))).scalar_one_or_none()
        if not user:
            user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if not user:
            user = User(email=email, name=name, auth_provider_id=sub)
            db.add(user)
            await db.commit()
            await db.refresh(user)

    app.storage.user["user_id"] = str(user.id)
    return RedirectResponse("/workspaces")