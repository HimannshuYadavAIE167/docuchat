import uuid
from nicegui import ui, app
from sqlalchemy import select, func
from app.db.session import AsyncSessionLocal
from app.models.tables import Workspace, Document
from app.services.storage import storage
from app.ui.pages.auth import require_user


@ui.page("/workspaces")
async def workspaces_page() -> None:
    dark = ui.dark_mode()
    dark.bind_value(app.storage.user, "dark_mode")

    async with AsyncSessionLocal() as db:
        user = await require_user(db)
        if not user:
            return

    with ui.header().classes("items-center justify-between px-6 border-b bg-white dark:bg-slate-900"):
        ui.label("DocuChat").classes("text-xl font-bold tracking-tight")
        with ui.row().classes("items-center gap-2"):
            ui.button("Settings", icon="settings", on_click=lambda: ui.navigate.to("/settings")).props("flat no-caps")
            ui.button(icon="dark_mode", on_click=dark.toggle).props("flat round")

    async def create_workspace_dialog() -> None:
        with ui.dialog() as dlg, ui.card().classes("w-96"):
            ui.label("Create workspace").classes("text-lg font-semibold")
            name_in = ui.input("Workspace name", placeholder="e.g. Research Papers").classes("w-full")

            async def submit() -> None:
                if not name_in.value or not name_in.value.strip():
                    return
                async with AsyncSessionLocal() as db:
                    ws = Workspace(owner_id=user.id, name=name_in.value.strip())
                    db.add(ws)
                    await db.commit()
                    await db.refresh(ws)
                dlg.close()
                ui.navigate.to(f"/w/{ws.id}")

            with ui.row().classes("w-full justify-end gap-2 mt-4"):
                ui.button("Cancel", on_click=dlg.close).props("flat")
                ui.button("Create", on_click=submit).props("color=primary")
        dlg.open()

    with ui.column().classes("max-w-5xl mx-auto w-full p-6 gap-6"):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("Your workspaces").classes("text-2xl font-bold")
            ui.button("+ New workspace", on_click=create_workspace_dialog).props("color=primary")

        grid = ui.row().classes("w-full gap-4 flex-wrap")

        async def load_cards() -> None:
            grid.clear()
            async with AsyncSessionLocal() as db:
                stmt = (
                    select(Workspace, func.count(Document.id))
                    .outerjoin(Document, Document.workspace_id == Workspace.id)
                    .where(Workspace.owner_id == user.id)
                    .group_by(Workspace.id)
                    .order_by(Workspace.created_at.desc())
                )
                rows = (await db.execute(stmt)).all()

            with grid:
                for ws, doc_count in rows:
                    with ui.card().classes("w-72 cursor-pointer hover:shadow-md transition").on(
                        "click", lambda _, wid=ws.id: ui.navigate.to(f"/w/{wid}")
                    ):
                        with ui.row().classes("w-full justify-between items-start no-wrap"):
                            ui.label(ws.name).classes("text-lg font-semibold truncate")

                            async def rename_ws(wid: uuid.UUID = ws.id, current_name: str = ws.name) -> None:
                                with ui.dialog() as dlg, ui.card().classes("w-96"):
                                    ui.label("Rename workspace").classes("text-lg font-semibold")
                                    new_name = ui.input("Workspace name", value=current_name).classes("w-full")

                                    async def save_name() -> None:
                                        val = (new_name.value or "").strip()
                                        if not val:
                                            return
                                        async with AsyncSessionLocal() as db:
                                            target = await db.get(Workspace, wid)
                                            if target and target.owner_id == user.id:
                                                target.name = val
                                                await db.commit()
                                        dlg.close()
                                        await load_cards()

                                    with ui.row().classes("w-full justify-end gap-2 mt-4"):
                                        ui.button("Cancel", on_click=dlg.close).props("flat")
                                        ui.button("Save", on_click=save_name).props("color=primary")
                                dlg.open()

                            async def delete_ws(wid: uuid.UUID = ws.id) -> None:
                                async with AsyncSessionLocal() as db:
                                    target = await db.get(Workspace, wid)
                                    if target and target.owner_id == user.id:
                                        await db.delete(target)
                                        await db.commit()
                                storage.delete_prefix(f"workspaces/{wid}/")
                                await load_cards()

                            with ui.button(icon="more_horiz").props("flat round dense").on("click.stop", lambda: None):
                                with ui.menu():
                                    ui.menu_item("Rename", on_click=rename_ws)
                                    ui.menu_item("Delete", on_click=delete_ws).classes("text-red-600")

                        ui.label(f"{doc_count} document(s)").classes("text-sm text-gray-500 mt-2")
                        ui.label(f"Created {ws.created_at.strftime('%Y-%m-%d')}").classes("text-xs text-gray-400")

                with ui.card().classes(
                    "w-72 h-32 items-center justify-center border-2 border-dashed cursor-pointer hover:bg-gray-50 dark:hover:bg-slate-800"
                ).on("click", create_workspace_dialog):
                    ui.label("+ Create a workspace").classes("text-gray-500 font-medium")

        await load_cards()