import base64
import json
import secrets
import uuid
from nicegui import ui, app, events
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from app.core.config import settings
from app.db.session import AsyncSessionLocal
from app.models.tables import Workspace, WorkspaceShare, Document, Chat, Message, Chunk, IngestionJob, Feedback
from app.services.chat import stream_chat_turn, verify_workspace_owner
from app.services.documents import create_uploaded_document, create_web_document, delete_document_and_assets
from app.services.export import export_chat_markdown, export_chat_pdf
from app.services.source_render import render_highlighted_page
from app.services.study_aids import generate_study_aid
from app.core.security import SecurityValidationError
from app.workers.ingest import ingest_document_task
from app.ui.pages.auth import require_user
from app.ui.state import WorkspaceUIState


@ui.page("/w/{workspace_id}")
async def workspace_chat_page(workspace_id: str, chat: str | None = None) -> None:
    ws_uuid = uuid.UUID(workspace_id)
    state = WorkspaceUIState()

    dark = ui.dark_mode()
    dark.bind_value(app.storage.user, "dark_mode")

    async with AsyncSessionLocal() as db:
        user = await require_user(db)
        if not user:
            return
        try:
            workspace = await verify_workspace_owner(db, ws_uuid, user.id)
        except PermissionError:
            ui.navigate.to("/workspaces")
            return

        all_workspaces = (
            await db.execute(select(Workspace).where(Workspace.owner_id == user.id).order_by(Workspace.created_at.desc()))
        ).scalars().all()

        active_chat: Chat | None = None
        if chat:
            candidate = await db.get(Chat, uuid.UUID(chat))
            if candidate and candidate.workspace_id == ws_uuid:
                active_chat = candidate
        if not active_chat:
            active_chat = (
                await db.execute(
                    select(Chat).where(Chat.workspace_id == ws_uuid).order_by(Chat.updated_at.desc()).limit(1)
                )
            ).scalar_one_or_none()
        if not active_chat:
            active_chat = Chat(workspace_id=ws_uuid, user_id=user.id, title="New chat")
            db.add(active_chat)
            await db.commit()
            await db.refresh(active_chat)

    active_chat_id = active_chat.id

    async def download_export(fmt: str) -> None:
        async with AsyncSessionLocal() as db:
            c = await db.get(Chat, active_chat_id)
            msgs = (
                await db.execute(
                    select(Message)
                    .options(selectinload(Message.citations))
                    .where(Message.chat_id == active_chat_id)
                    .order_by(Message.created_at.asc())
                )
            ).scalars().all()
        if fmt == "md":
            ui.download(export_chat_markdown(c, msgs).encode("utf-8"), filename="docuchat_export.md")
        else:
            ui.download(export_chat_pdf(c, msgs), filename="docuchat_export.pdf")

    async def open_study_aids_dialog() -> None:
        with ui.dialog() as dlg, ui.card().classes("w-[760px] max-w-[95vw] max-h-[85vh] overflow-auto p-6 gap-4"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Auto-Generated Study Aids").classes("text-xl font-bold")
                ui.button(icon="close", on_click=dlg.close).props("flat round dense")

            with ui.row().classes("w-full items-center gap-2"):
                aid_type_sel = ui.toggle(
                    {"outline": "Study Outline", "flashcards": "Flashcards", "quiz": "Practice Quiz"},
                    value="outline",
                )
                gen_btn = ui.button("Generate", icon="auto_awesome").props("color=primary")

            result_box = ui.column().classes("w-full gap-3 mt-2")
            with result_box:
                ui.label("Select a study aid type and click Generate (uses your selected document scope).").classes(
                    "text-sm text-gray-500"
                )

            async def run_generate() -> None:
                gen_btn.disable()
                result_box.clear()
                with result_box:
                    ui.spinner(size="lg")
                    ui.label("Generating grounded study material...").classes("text-sm text-gray-500")
                try:
                    async with AsyncSessionLocal() as db:
                        payload = await generate_study_aid(
                            db, user, ws_uuid, aid_type_sel.value, scope_select.value or None
                        )
                except Exception as exc:
                    result_box.clear()
                    with result_box:
                        ui.label(f"Could not generate study aid: {exc}").classes("text-red-500 text-sm")
                    gen_btn.enable()
                    return

                result_box.clear()
                with result_box:
                    if payload["type"] == "outline":
                        ui.markdown(payload["markdown"]).classes("w-full")
                    elif payload["type"] == "flashcards":
                        for idx, card in enumerate(payload.get("cards", []), start=1):
                            with ui.card().classes("w-full p-4 bg-gray-50 dark:bg-slate-800"):
                                ui.label(f"Card {idx}: {card.get('front', '')}").classes("font-semibold")
                                with ui.expansion("Show Answer", icon="visibility").classes("w-full mt-1"):
                                    ui.label(card.get("back", "")).classes("text-sm")
                                    ui.badge(card.get("source", ""), color="primary").classes("mt-1")
                    elif payload["type"] == "quiz":
                        selections: dict[int, int] = {}
                        feedback_labels: dict[int, ui.label] = {}
                        for q_idx, item in enumerate(payload.get("questions", [])):
                            with ui.card().classes("w-full p-4 bg-gray-50 dark:bg-slate-800 gap-2"):
                                ui.label(f"Q{q_idx + 1}. {item.get('question', '')}").classes("font-semibold")
                                opts = {i: opt for i, opt in enumerate(item.get("options", []))}
                                ui.radio(
                                    options=opts,
                                    on_change=lambda e, qi=q_idx: selections.update({qi: int(e.value)}),
                                )
                                fb_lbl = ui.label("").classes("text-sm")
                                fb_lbl.set_visibility(False)
                                feedback_labels[q_idx] = fb_lbl

                        def grade_quiz() -> None:
                            score = 0
                            qs = payload.get("questions", [])
                            for q_idx, item in enumerate(qs):
                                correct = int(item.get("answer_index", 0))
                                picked = selections.get(q_idx)
                                lbl = feedback_labels[q_idx]
                                lbl.set_visibility(True)
                                if picked == correct:
                                    score += 1
                                    lbl.set_text(f"Correct! {item.get('explanation', '')} ({item.get('source', '')})")
                                    lbl.classes(replace="text-sm text-green-600 font-medium")
                                else:
                                    lbl.set_text(
                                        f"Incorrect (Answer: {item['options'][correct]}). {item.get('explanation', '')} ({item.get('source', '')})"
                                    )
                                    lbl.classes(replace="text-sm text-red-600 font-medium")
                            ui.notify(f"Quiz score: {score} / {len(qs)}", type="positive")

                        ui.button("Check Answers", on_click=grade_quiz).props("color=primary")

                gen_btn.enable()

            gen_btn.on("click", run_generate)
        dlg.open()

    async def open_share_dialog() -> None:
        with ui.dialog() as dlg, ui.card().classes("w-[520px] max-w-[95vw] p-6 gap-4"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Share Read-Only Link").classes("text-lg font-bold")
                ui.button(icon="close", on_click=dlg.close).props("flat round dense")

            ui.label(
                "Anyone with an active link can view conversations and inspect highlighted citations in read-only mode."
            ).classes("text-sm text-gray-500")

            shares_col = ui.column().classes("w-full gap-2")

            async def render_shares() -> None:
                shares_col.clear()
                async with AsyncSessionLocal() as db:
                    rows = (
                        await db.execute(
                            select(WorkspaceShare)
                            .where(WorkspaceShare.workspace_id == ws_uuid, WorkspaceShare.is_active.is_(True))
                            .order_by(WorkspaceShare.created_at.desc())
                        )
                    ).scalars().all()
                with shares_col:
                    if not rows:
                        ui.label("No active share links yet.").classes("text-xs text-gray-400")
                    for sh in rows:
                        share_url = f"{settings.APP_BASE_URL}/shared/{sh.token}"
                        scope_tag = "Current chat" if sh.chat_id else "Entire workspace"
                        with ui.card().classes("w-full p-3 bg-gray-50 dark:bg-slate-800"):
                            with ui.row().classes("w-full items-center justify-between no-wrap"):
                                ui.label(f"{scope_tag}: {share_url}").classes("text-xs font-mono truncate")
                                with ui.row().classes("gap-1 no-wrap"):
                                    ui.button(
                                        icon="content_copy",
                                        on_click=lambda _, u=share_url: (
                                            ui.run_javascript(f"navigator.clipboard.writeText({json.dumps(u)})"),
                                            ui.notify("Copied share link!", type="positive"),
                                        ),
                                    ).props("flat round dense size=sm").tooltip("Copy link")

                                    async def revoke_share(sid: uuid.UUID = sh.id) -> None:
                                        async with AsyncSessionLocal() as db:
                                            target = await db.get(WorkspaceShare, sid)
                                            if target:
                                                target.is_active = False
                                                await db.commit()
                                        await render_shares()

                                    ui.button(icon="delete", on_click=revoke_share).props(
                                        "flat round dense size=sm color=negative"
                                    ).tooltip("Revoke link")

            async def create_share(chat_only: bool) -> None:
                async with AsyncSessionLocal() as db:
                    sh = WorkspaceShare(
                        workspace_id=ws_uuid,
                        chat_id=active_chat_id if chat_only else None,
                        token=secrets.token_urlsafe(24),
                        is_active=True,
                    )
                    db.add(sh)
                    await db.commit()
                await render_shares()

            with ui.row().classes("w-full gap-2"):
                ui.button("Create Chat Link", icon="link", on_click=lambda: create_share(True)).props(
                    "outline color=primary size=sm"
                )
                ui.button("Create Workspace Link", icon="public", on_click=lambda: create_share(False)).props(
                    "outline color=secondary size=sm"
                )

            await render_shares()
        dlg.open()

    with ui.header().classes("items-center justify-between px-4 border-b bg-white dark:bg-slate-900"):
        with ui.row().classes("items-center gap-2"):
            ui.button(icon="menu", on_click=lambda: left_drawer.toggle()).props("flat round dense")
            ui.button("DocuChat", on_click=lambda: ui.navigate.to("/workspaces")).props("flat no-caps").classes("font-bold")
            ui.label(f"/ {workspace.name}").classes("text-gray-500")
        with ui.row().classes("items-center gap-1"):
            ui.button("Study Aids", icon="school", on_click=open_study_aids_dialog).props("flat dense no-caps")
            ui.button("Share", icon="share", on_click=open_share_dialog).props("flat dense no-caps")
            with ui.button("Export", icon="download").props("flat dense no-caps"):
                with ui.menu():
                    ui.menu_item("Export Markdown (.md)", on_click=lambda: download_export("md"))
                    ui.menu_item("Export PDF (.pdf)", on_click=lambda: download_export("pdf"))
            ui.button(icon="settings", on_click=lambda: ui.navigate.to("/settings")).props("flat round dense")
            ui.button(icon="dark_mode", on_click=dark.toggle).props("flat round dense")
            ui.button(icon="description", on_click=lambda: right_drawer.toggle()).props("flat round dense")

    # Left Sidebar
    left_drawer = ui.left_drawer(value=True).classes("border-r p-3 bg-gray-50 dark:bg-slate-900")
    with left_drawer:
        ws_map = {str(w.id): w.name for w in all_workspaces}
        ui.select(
            options=ws_map,
            value=str(ws_uuid),
            on_change=lambda e: ui.navigate.to(f"/w/{e.value}") if e.value != str(ws_uuid) else None,
        ).props("dense outlined").classes("w-full mb-2")

        async def new_chat() -> None:
            async with AsyncSessionLocal() as db:
                c = Chat(workspace_id=ws_uuid, user_id=user.id, title="New chat")
                db.add(c)
                await db.commit()
                await db.refresh(c)
            ui.navigate.to(f"/w/{ws_uuid}?chat={c.id}")

        ui.button("+ New chat", on_click=new_chat).props("color=primary outline").classes("w-full mb-2")
        search_in = ui.input(placeholder="Search chats").props("dense outlined clearable").classes("w-full mb-2")
        chat_list_col = ui.column().classes("w-full gap-1")

    # Right Panel
    right_drawer = ui.right_drawer(value=True).classes("border-l p-3 bg-gray-50 dark:bg-slate-900 w-96")
    with right_drawer:
        with ui.tabs().classes("w-full") as right_tabs:
            docs_tab = ui.tab("Documents")
            source_tab = ui.tab("Source")

        with ui.tab_panels(right_tabs, value=docs_tab).classes("w-full bg-transparent"):
            with ui.tab_panel(docs_tab).classes("p-0 pt-2 gap-3"):
                async def handle_upload(e: events.UploadEventArguments) -> None:
                    raw = await e.file.read()
                    filename = e.file.name
                    try:
                        async with AsyncSessionLocal() as db:
                            await create_uploaded_document(db, user, ws_uuid, filename, raw)
                        ui.notify(f"Uploaded {filename}; processing in background.", type="positive")
                        await refresh_documents()
                    except SecurityValidationError as exc:
                        ui.notify(exc.message, type="negative")

                ui.upload(
                    label="Drop PDF, DOCX, or TXT files here",
                    multiple=True,
                    auto_upload=True,
                    on_upload=handle_upload,
                ).classes("w-full")

                with ui.row().classes("w-full items-center gap-1"):
                    url_in = ui.input(placeholder="https://example.com/article").props("dense outlined").classes("flex-grow")

                    async def add_url() -> None:
                        if not url_in.value or not url_in.value.strip():
                            return
                        try:
                            async with AsyncSessionLocal() as db:
                                await create_web_document(db, user, ws_uuid, url_in.value.strip())
                            url_in.set_value("")
                            ui.notify("Web page queued for ingestion.", type="positive")
                            await refresh_documents()
                        except SecurityValidationError as exc:
                            ui.notify(exc.message, type="negative")

                    ui.button("Add URL", on_click=add_url).props("dense outline color=primary")

                docs_list_col = ui.column().classes("w-full gap-2")

            with ui.tab_panel(source_tab).classes("p-0 pt-2 gap-2"):
                source_caption = ui.label("Click any citation chip to inspect the highlighted passage.").classes("text-xs text-gray-500")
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
        right_drawer.show()
        right_tabs.set_value(source_tab)

    # Center Panel
    with ui.column().classes("max-w-3xl mx-auto w-full h-[calc(100vh-80px)] justify-between p-4"):
        messages_scroll = ui.scroll_area().classes("w-full flex-grow pr-2")
        with messages_scroll:
            messages_col = ui.column().classes("w-full gap-4")

        with ui.column().classes("w-full gap-2 pt-2 border-t"):
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                scope_select = ui.select(
                    options={},
                    multiple=True,
                    label="Scope (leave empty for All documents)",
                ).props("dense outlined use-chips").classes("flex-grow")
                compare_switch = ui.switch("Compare docs").tooltip(
                    "Balances retrieval equally across selected/all documents for side-by-side comparison"
                )

            with ui.row().classes("w-full items-center gap-2"):
                prompt_input = ui.input(placeholder="Ask or compare across your documents...").props("outlined").classes("flex-grow")
                send_btn = ui.button("Send").props("color=primary")
                stop_btn = ui.button("Stop").props("color=negative")
                stop_btn.set_visibility(False)

    async def open_rename_chat_dialog(cid: uuid.UUID, current_title: str) -> None:
        with ui.dialog() as dlg, ui.card().classes("w-96"):
            ui.label("Rename chat").classes("text-lg font-semibold")
            title_in = ui.input("Chat title", value=current_title).classes("w-full")

            async def save_title() -> None:
                val = (title_in.value or "").strip()
                if not val:
                    return
                async with AsyncSessionLocal() as db:
                    target = await db.get(Chat, cid)
                    if target and target.workspace_id == ws_uuid:
                        target.title = val[:120]
                        await db.commit()
                dlg.close()
                await refresh_chats()

            with ui.row().classes("w-full justify-end gap-2 mt-4"):
                ui.button("Cancel", on_click=dlg.close).props("flat")
                ui.button("Save", on_click=save_title).props("color=primary")
        dlg.open()

    async def delete_chat_item(cid: uuid.UUID) -> None:
        async with AsyncSessionLocal() as db:
            target = await db.get(Chat, cid)
            if target and target.workspace_id == ws_uuid:
                await db.delete(target)
                await db.commit()
        if cid == active_chat_id:
            ui.navigate.to(f"/w/{ws_uuid}")
        else:
            await refresh_chats()

    async def refresh_chats() -> None:
        q = (search_in.value or "").strip().lower()
        async with AsyncSessionLocal() as db:
            chats = (
                await db.execute(
                    select(Chat).where(Chat.workspace_id == ws_uuid).order_by(Chat.updated_at.desc())
                )
            ).scalars().all()
        chat_list_col.clear()
        with chat_list_col:
            for c in chats:
                if q and q not in c.title.lower():
                    continue
                active_cls = "bg-blue-100 dark:bg-slate-800 font-semibold" if c.id == active_chat_id else ""
                with ui.row().classes(f"w-full items-center justify-between rounded px-1 no-wrap {active_cls}"):
                    ui.button(
                        c.title,
                        on_click=lambda _, cid=c.id: ui.navigate.to(f"/w/{ws_uuid}?chat={cid}"),
                    ).props("flat align=left no-caps dense").classes("flex-grow truncate text-left")

                    with ui.button(icon="more_horiz").props("flat round dense size=sm").on("click.stop", lambda: None):
                        with ui.menu():
                            ui.menu_item("Rename", on_click=lambda _, cid=c.id, t=c.title: open_rename_chat_dialog(cid, t))
                            ui.menu_item("Delete", on_click=lambda _, cid=c.id: delete_chat_item(cid)).classes("text-red-600")

    search_in.on("update:model-value", refresh_chats)

    async def refresh_documents() -> None:
        async with AsyncSessionLocal() as db:
            docs = (
                await db.execute(
                    select(Document).where(Document.workspace_id == ws_uuid).order_by(Document.created_at.desc())
                )
            ).scalars().all()
            jobs = (
                await db.execute(
                    select(IngestionJob)
                    .where(IngestionJob.document_id.in_([d.id for d in docs]))
                    .order_by(IngestionJob.started_at.desc())
                )
            ).scalars().all() if docs else []

        stage_by_doc = {}
        for j in jobs:
            stage_by_doc.setdefault(j.document_id, j.stage)

        ready_options = {str(d.id): d.filename for d in docs if d.status == "READY"}
        scope_select.set_options(ready_options)

        docs_list_col.clear()
        with docs_list_col:
            for d in docs:
                with ui.card().classes("w-full p-2.5"):
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label(d.filename).classes("text-sm font-medium truncate max-w-[180px]")
                        color = {"READY": "green", "FAILED": "red"}.get(d.status, "amber")
                        label = d.status if d.status != "PROCESSING" else stage_by_doc.get(d.id, "PROCESSING")
                        ui.badge(label, color=color)

                    if d.summary:
                        ui.label(d.summary).classes("text-xs text-gray-500 mt-1 line-clamp-2")

                    if d.status == "FAILED":
                        ui.label(d.error_message or "Failed").classes("text-xs text-red-500 mt-1")
                        ui.button(
                            "Retry",
                            on_click=lambda _, did=str(d.id): ingest_document_task.delay(did),
                        ).props("dense outline color=primary size=sm").classes("mt-1")

                    async def delete_doc(did: uuid.UUID = d.id) -> None:
                        async with AsyncSessionLocal() as db:
                            await delete_document_and_assets(db, user, ws_uuid, did)
                        await refresh_documents()
                        await render_messages()

                    ui.button("Delete", on_click=delete_doc).props("flat dense size=xs color=grey")

    async def save_feedback(msg_id: uuid.UUID, rating: int, comment: str | None = None) -> None:
        async with AsyncSessionLocal() as db:
            existing = (await db.execute(select(Feedback).where(Feedback.message_id == msg_id))).scalar_one_or_none()
            if existing:
                existing.rating = rating
                if comment is not None:
                    existing.comment = comment
            else:
                db.add(Feedback(message_id=msg_id, rating=rating, comment=comment))
            await db.commit()
        ui.notify("Feedback recorded.", type="positive")

    async def open_downvote_dialog(msg_id: uuid.UUID) -> None:
        with ui.dialog() as dlg, ui.card().classes("w-96"):
            ui.label("What went wrong with this answer?").classes("text-base font-semibold")
            comment_in = ui.input("Optional comment (e.g. wrong page, missed table)").classes("w-full")

            async def submit_fb() -> None:
                await save_feedback(msg_id, -1, (comment_in.value or "").strip() or None)
                dlg.close()

            with ui.row().classes("w-full justify-end gap-2 mt-4"):
                ui.button("Skip", on_click=lambda: dlg.close()).props("flat")
                ui.button("Submit", on_click=submit_fb).props("color=primary")
        await save_feedback(msg_id, -1)
        dlg.open()

    async def render_messages() -> None:
        async with AsyncSessionLocal() as db:
            msgs = (
                await db.execute(
                    select(Message)
                    .options(selectinload(Message.citations))
                    .where(Message.chat_id == active_chat_id)
                    .order_by(Message.created_at.asc())
                )
            ).scalars().all()

            docs = (
                await db.execute(select(Document).where(Document.workspace_id == ws_uuid, Document.status == "READY"))
            ).scalars().all()

            chunk_ids = [c.chunk_id for m in msgs for c in m.citations if c.chunk_id]
            chunk_rows = (
                await db.execute(
                    select(Chunk, Document.file_type, Document.storage_key)
                    .join(Document, Chunk.document_id == Document.id)
                    .where(Chunk.id.in_(chunk_ids))
                )
            ).all() if chunk_ids else []
            chunk_lookup = {ch.id: (ch, ft, sk) for ch, ft, sk in chunk_rows}

        messages_col.clear()
        with messages_col:
            if not msgs:
                ui.label("Upload documents on the right, then ask a question grounded in your files.").classes(
                    "text-gray-400 text-center mt-10"
                )
                suggestions = [q for d in docs for q in (d.suggested_questions or [])][:4]
                if suggestions:
                    with ui.row().classes("w-full justify-center gap-2 flex-wrap mt-2"):
                        for sq in suggestions:
                            ui.button(
                                sq,
                                on_click=lambda _, text=sq: (prompt_input.set_value(text), on_send()),
                            ).props("outline rounded no-caps size=sm")

            for m in msgs:
                if m.role == "user":
                    with ui.row().classes("w-full justify-end"):
                        ui.label(m.content).classes("bg-blue-600 text-white px-4 py-2 rounded-2xl max-w-xl")
                else:
                    with ui.card().classes("w-full bg-white dark:bg-slate-800"):
                        ui.markdown(m.content or f"*{m.status}...*")
                        if m.status == "STOPPED":
                            ui.label("Generation stopped.").classes("text-xs text-amber-600")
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
                        with ui.row().classes("w-full justify-end gap-1 mt-1"):
                            ui.button(
                                icon="refresh",
                                on_click=lambda _, mid=m.id: on_send(regenerate_id=mid),
                            ).props("flat round size=xs").tooltip("Regenerate")
                            ui.button(
                                icon="thumb_up",
                                on_click=lambda _, mid=m.id: save_feedback(mid, 1),
                            ).props("flat round size=xs").tooltip("Helpful")
                            ui.button(
                                icon="thumb_down",
                                on_click=lambda _, mid=m.id: open_downvote_dialog(mid),
                            ).props("flat round size=xs").tooltip("Not helpful")
        messages_scroll.scroll_to(percent=1.0)

    async def on_send(regenerate_id: uuid.UUID | None = None) -> None:
        if state.is_streaming:
            return
        question = ""
        if regenerate_id is None:
            question = (prompt_input.value or "").strip()
            if not question:
                return
            prompt_input.set_value("")

        state.is_streaming = True
        state.stop_signal = {"stop": False}
        send_btn.set_visibility(False)
        stop_btn.set_visibility(True)

        with messages_col:
            if regenerate_id is None:
                with ui.row().classes("w-full justify-end"):
                    ui.label(question).classes("bg-blue-600 text-white px-4 py-2 rounded-2xl max-w-xl")
            stream_card = ui.card().classes("w-full bg-white dark:bg-slate-800")
            with stream_card:
                stream_md = ui.markdown("*Searching your documents...*")
        messages_scroll.scroll_to(percent=1.0)

        buffer = ""
        async with AsyncSessionLocal() as db:
            async for ev in stream_chat_turn(
                db=db,
                user=user,
                workspace_id=ws_uuid,
                chat_id=active_chat_id,
                question=question,
                scope_document_ids=scope_select.value or None,
                stop_flag=state.stop_signal,
                regenerate_message_id=regenerate_id,
                compare_mode=bool(compare_switch.value),
            ):
                if ev["type"] == "status" and ev["status"] == "GENERATING":
                    stream_md.set_content("|")
                elif ev["type"] == "token":
                    buffer += ev["text"]
                    stream_md.set_content(buffer + " |")
                    messages_scroll.scroll_to(percent=1.0)
                elif ev["type"] == "error":
                    ui.notify(ev["message"], type="negative")

        state.is_streaming = False
        send_btn.set_visibility(True)
        stop_btn.set_visibility(False)
        await refresh_chats()
        await render_messages()

    send_btn.on("click", lambda: on_send())
    prompt_input.on("keydown.enter", lambda: on_send())
    stop_btn.on("click", lambda: state.stop_signal.update({"stop": True}))

    await refresh_chats()
    await refresh_documents()
    await render_messages()
    ui.timer(2.0, refresh_documents)