from datetime import date
from nicegui import ui, app
from sqlalchemy import select, func
from app.core.config import settings
from app.db.session import AsyncSessionLocal
from app.models.tables import Workspace, Document, UsageRecord
from app.services.storage import storage
from app.ui.pages.auth import require_user


@ui.page("/settings")
async def settings_page() -> None:
    dark = ui.dark_mode()
    dark.bind_value(app.storage.user, "dark_mode")

    async with AsyncSessionLocal() as db:
        user = await require_user(db)
        if not user:
            return

        usage = (
            await db.execute(select(UsageRecord).where(UsageRecord.user_id == user.id, UsageRecord.day == date.today()))
        ).scalar_one_or_none()
        used_msgs = usage.messages_count if usage else 0
        used_bytes = (
            await db.execute(
                select(func.coalesce(func.sum(Document.size_bytes), 0))
                .join(Workspace, Document.workspace_id == Workspace.id)
                .where(Workspace.owner_id == user.id)
            )
        ).scalar_one()
        workspaces = (await db.execute(select(Workspace).where(Workspace.owner_id == user.id))).scalars().all()

    msg_limit = settings.DAILY_MESSAGE_LIMIT_FREE if user.plan == "free" else settings.DAILY_MESSAGE_LIMIT_FREE * 20
    storage_limit_mb = settings.STORAGE_LIMIT_MB_FREE if user.plan == "free" else settings.STORAGE_LIMIT_MB_FREE * 20
    used_mb = round(int(used_bytes) / (1024 * 1024), 2)

    with ui.header().classes("items-center justify-between px-6 border-b bg-white dark:bg-slate-900"):
        ui.button("<- Workspaces", on_click=lambda: ui.navigate.to("/workspaces")).props("flat no-caps")
        ui.label("Settings").classes("font-bold text-lg")
        ui.button("Sign out", on_click=lambda: (app.storage.user.clear(), ui.navigate.to("/auth"))).props("flat color=negative")

    with ui.column().classes("max-w-2xl mx-auto w-full p-6 gap-6"):
        with ui.card().classes("w-full p-5 gap-2"):
            ui.label("Profile & Appearance").classes("text-lg font-semibold")
            ui.label(f"Name: {user.name or 'User'}")
            ui.label(f"Email: {user.email}")
            ui.label(f"Plan: {user.plan.upper()}")
            ui.switch("Dark mode").bind_value(dark)

        with ui.card().classes("w-full p-5 gap-3"):
            ui.label("Usage & Quota").classes("text-lg font-semibold")
            ui.label(f"Daily messages: {used_msgs} / {msg_limit}")
            ui.linear_progress(value=min(1.0, used_msgs / max(1, msg_limit))).props("color=primary")
            ui.label(f"Workspace storage: {used_mb} MB / {storage_limit_mb} MB")
            ui.linear_progress(value=min(1.0, used_mb / max(1, storage_limit_mb))).props("color=secondary")

        with ui.card().classes("w-full p-5 border border-red-300 gap-3"):
            ui.label("Danger Zone").classes("text-lg font-semibold text-red-600")
            ui.label(
                "Permanently delete your account, workspaces, uploaded files, vector chunks, and chat history."
            ).classes("text-sm text-gray-600")

            async def confirm_delete_account() -> None:
                with ui.dialog() as dlg, ui.card().classes("w-96"):
                    ui.label("Delete account and all data?").classes("text-lg font-bold")
                    ui.label("This action cannot be undone.").classes("text-sm text-gray-500")

                    async def execute_delete() -> None:
                        for ws in workspaces:
                            storage.delete_prefix(f"workspaces/{ws.id}/")
                        async with AsyncSessionLocal() as db:
                            target = await db.get(type(user), user.id)
                            if target:
                                await db.delete(target)
                                await db.commit()
                        app.storage.user.clear()
                        dlg.close()
                        ui.navigate.to("/")

                    with ui.row().classes("w-full justify-end gap-2 mt-4"):
                        ui.button("Cancel", on_click=dlg.close).props("flat")
                        ui.button("Delete permanently", on_click=execute_delete).props("color=negative")
                dlg.open()

            ui.button("Delete my account and all data", on_click=confirm_delete_account).props("color=negative outline")