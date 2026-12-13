import pymupdf
from app.models.tables import Chat, Message


def export_chat_markdown(chat: Chat, messages: list[Message]) -> str:
    lines = [f"# {chat.title}\n"]
    for m in messages:
        speaker = "User" if m.role == "user" else "DocuChat"
        lines.append(f"## {speaker}\n\n{m.content}\n")
        if m.citations:
            sources = ", ".join(f"[{c.rank}] {c.snapshot_source}" for c in m.citations)
            lines.append(f"**Sources:** {sources}\n")
        lines.append("---\n")
    return "\n".join(lines)


def export_chat_pdf(chat: Chat, messages: list[Message]) -> bytes:
    md_text = export_chat_markdown(chat, messages)
    doc = pymupdf.open()
    page = doc.new_page()
    rect = pymupdf.Rect(48, 48, page.rect.width - 48, page.rect.height - 48)

    for paragraph in md_text.split("\n\n"):
        if not paragraph.strip():
            continue
        rc = page.insert_textbox(rect, paragraph + "\n", fontsize=10.5, fontname="helv")
        if rc < 0:
            page = doc.new_page()
            rect = pymupdf.Rect(48, 48, page.rect.width - 48, page.rect.height - 48)
            page.insert_textbox(rect, paragraph + "\n", fontsize=10.5, fontname="helv")
        else:
            used_height = rect.height - rc
            rect.y0 += used_height + 6

    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes