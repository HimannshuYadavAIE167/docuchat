import base64
from nicegui import ui, app
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from app.db.session import AsyncSessionLocal
from app.models.tables import WorkspaceShare, Workspace, Chat, Message, Chunk, Document
from app.services.source_render import render_highlighted_page


@ui.page("/shared/{token}")
async def shared_workspace_page(token: str, chat: str | None = None) -> None:
    dark = ui.dark_mode()
    dark.bind_value(app.storage.user, "dark_mode")

    async with AsyncSessionLocal() as db:
        share = (
            await db.execute(
                select(WorkspaceShare).where(WorkspaceShare.token == token, WorkspaceShare.is_active.is_(True))
            )
        ).scalar_one_or_none()

        if not share:
            with ui.column().classes("max-w-lg mx-auto mt-24 p-6 items-center text-center gap-4"):
                ui.label("Shared Link Unavailable").classes("text-2xl font-bold")
                ui.label("This workspace share link has expired or been revoked by its owner.").classes("text-gray-500")
                ui.button("Go to DocuChat", on_click=lambda: ui.navigate.to("/")).props("color=primary")
            return

        workspace = await db.get(Workspace, share.workspace_id)
        if share.chat_id:
            chats = (await db.execute(select(Chat).where(Chat.id == share.chat_id))).scalars().all()
        else:
            chats = (
                await db.execute(
                    select(Chat).where(Chat.workspace_id == share.workspace_id).order_by(Chat.updated_at.desc())
                )
            ).scalars().all()

        active_chat = None
        if chat:
            active_chat = next((c for c in chats if str(c.id) == chat), None)
        if not active_chat and chats:
            active_chat = chats[0]

        msgs = []
        chunk_lookup = {}
        if active_chat:
            msgs = (
                await db.execute(
                    select(Message)
                    .options(selectinload(Message.citations))
                    .where(Message.chat_id == active_chat.id)
                    .order_by(Message.created_at.asc())
                )
            ).scalars().all()

            chunk_ids = [c.chunk_id for m in msgs for c in m.citations if c.chunk_id]
            if chunk_ids:
                chunk_rows = (
                    await db.execute(
                        select(Chunk, Document.file_type, Document.storage_key)
                        .join(Document, Chunk.document_id == Document.id)
                        .where(Chunk.id.in_(chunk_ids))
                    )
                ).all()
                chunk_lookup = {ch.id: (ch, ft, sk) for ch, ft, sk in chunk_rows}

    with ui.header().classes("items-center justify-between px-4 border-b bg-white dark:bg-slate-900"):
        with ui.row().classes("items-center gap-2"):
            ui.label("DocuChat").classes("font-bold text-lg")
            ui.label(f"/ {workspace.name if workspace else 'Shared Workspace'}").classes("text-gray-500")
            ui.badge("Read-Only Shared View", color="teal")
        with ui.row().classes("items-center gap-2"):
            ui.button(icon="dark_mode", on_click=dark.toggle).props("flat round dense")
            ui.button(icon="description", on_click=lambda: source_drawer.toggle()).props("flat round dense")

    if len(chats) > 1:
        with ui.left_drawer(value=True).classes("border-r p-3 bg-gray-50 dark:bg-slate-900"):
            ui.label("Shared Chats").classes("text-xs font-semibold uppercase text-gray-500 mb-2")
            for c in chats:
                cls = "bg-blue-100 dark:bg-slate-800 font-semibold" if active_chat and c.id == active_chat.id else ""
                ui.button(
                    c.title,
                    on_click=lambda _, cid=c.id: ui.navigate.to(f"/shared/{token}?chat={cid}"),
                ).props("flat align=left no-caps dense").classes(f"w-full truncate {cls}")

    source_drawer = ui.right_drawer(value=False).classes("border-l p-3 bg-gray-50 dark:bg-slate-900 w-96")
    with source_drawer:
        ui.label("Cited Source Passage").classes("font-semibold text-sm mb-1")
        source_caption = ui.label("Click any citation chip to inspect its source.").classes("text-xs text-gray-500 mb-2")
        source_image = ui.image().classes("w-full border rounded")
        source_image.set_visibility(False)
        source_text_box = ui.markdown("").classes("p-3 rounded border bg-yellow-50 dark:bg-slate-800 text-sm")
        source_text_box.set_visibility(False)

    async def open_citation(
        file_type: str,
        storage_key: str,
        page_number: int,
        bbox: list | None,
        label: str,
        snippet: str,
    ) -> None:
        source_caption.set_text(f"Source: {label}")
        if file_type == "pdf":
            png = render_highlighted_page(storage_key, page_number, bbox, fallback_snippet=snippet)
            b64 = base64.b64encode(png).decode("ascii")
            source_image.set_source(f"data:image/png;base64,{b64}")
            source_image.set_visibility(True)
            source_text_box.set_visibility(False)
        else:
            source_image.set_visibility(False)
            source_text_box.set_content(f"**Matched Passage:**\n\n> {snippet}")
            source_text_box.set_visibility(True)
        source_drawer.show()

    with ui.column().classes("max-w-3xl mx-auto w-full p-6 gap-4"):
        if not msgs:
            ui.label("No messages in this shared conversation yet.").classes("text-gray-400 text-center mt-12")
        for m in msgs:
            if m.role == "user":
                with ui.row().classes("w-full justify-end"):
                    ui.label(m.content).classes("bg-blue-600 text-white px-4 py-2 rounded-2xl max-w-xl")
            else:
                with ui.card().classes("w-full bg-white dark:bg-slate-800"):
                    ui.markdown(m.content)
                    if m.citations:
                        with ui.row().classes("gap-2 flex-wrap mt-2"):
                            for cit in m.citations:
                                if cit.chunk_id and cit.chunk_id in chunk_lookup:
                                    ch, ft, sk = chunk_lookup[cit.chunk_id]
                                    ui.button(
                                        cit.snapshot_source,
                                        on_click=lambda _, f=ft, s=sk, p=ch.page_number, b=ch.bbox, lbl=cit.snapshot_source, txt=cit.snapshot_text: open_citation(
                                            f, s, p, b, lbl, txt
                                        ),
                                    ).props("outline rounded size=sm color=primary")
                                else:
                                    ui.badge(f"{cit.snapshot_source} (source removed)", color="grey")