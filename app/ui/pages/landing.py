from nicegui import ui
from app.db.session import AsyncSessionLocal
from app.ui.pages.auth import get_current_user


@ui.page("/")
async def landing_page() -> None:
    async with AsyncSessionLocal() as db:
        if await get_current_user(db):
            ui.navigate.to("/workspaces")
            return

    with ui.header().classes("items-center justify-between px-8 border-b bg-white dark:bg-slate-900"):
        ui.label("DocuChat").classes("text-xl font-bold")
        ui.button("Sign in", on_click=lambda: ui.navigate.to("/auth")).props("color=primary")

    with ui.column().classes("max-w-4xl mx-auto py-20 px-6 items-center text-center gap-6"):
        ui.label("Chat with your documents—with verifiable page citations.").classes("text-4xl font-extrabold leading-tight")
        ui.label(
            "Create isolated workspaces, upload PDFs, DOCX, TXT, or web links, and get streamed answers "
            "grounded strictly in your sources with clickable highlighted page previews."
        ).classes("text-lg text-gray-600 max-w-2xl")
        ui.button("Get started", on_click=lambda: ui.navigate.to("/auth")).props("color=primary size=lg")

        with ui.row().classes("w-full justify-center gap-4 mt-10 flex-wrap text-left"):
            for title, desc in [
                ("Strict Grounding", "Answers cite exact file and page passages or return 'Not found in your documents.'"),
                ("Visual Source Viewer", "Click any inline citation chip to inspect the highlighted PDF page."),
                ("Workspace Isolation", "Every document, vector chunk, and chat is scoped to your private workspace."),
            ]:
                with ui.card().classes("w-72 p-5"):
                    ui.label(title).classes("font-bold text-base mb-1")
                    ui.label(desc).classes("text-sm text-gray-500")