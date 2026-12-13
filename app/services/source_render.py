import pymupdf
from app.services.storage import storage


def render_highlighted_page(
    storage_key: str,
    page_number: int,
    bboxes: list[list[float]] | None,
    fallback_snippet: str = "",
) -> bytes:
    pdf_bytes = storage.get_bytes(storage_key)
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    page_idx = max(0, min(page_number - 1, len(doc) - 1))
    page = doc[page_idx]

    rects = [pymupdf.Rect(*box) for box in (bboxes or []) if len(box) == 4]
    if not rects and fallback_snippet:
        rects = page.search_for(fallback_snippet[:90].strip())

    for rect in rects:
        page.draw_rect(
            rect,
            color=(0.95, 0.72, 0.0),
            fill=(1.0, 0.93, 0.25),
            fill_opacity=0.35,
            width=1.2,
            overlay=True,
        )

    png_bytes = page.get_pixmap(dpi=150).tobytes("png")
    doc.close()
    return png_bytes