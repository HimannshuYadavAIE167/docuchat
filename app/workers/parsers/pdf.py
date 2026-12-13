import re
import pymupdf
from dataclasses import dataclass
from app.workers.ocr import ocr_pdf_page


class PermanentDocumentError(Exception):
    pass


@dataclass
class PageBlock:
    page_number: int
    text: str
    bbox: list[float] | None


def clean_text(raw: str) -> str:
    text = re.sub(r"(\w+)-\n(\w+)", r"\1\2", raw)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def parse_pdf(data: bytes) -> tuple[int, list[PageBlock], bool]:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PermanentDocumentError("This PDF is corrupted and could not be opened.") from exc

    if doc.needs_pass:
        raise PermanentDocumentError("This PDF is password protected.")

    blocks_out: list[PageBlock] = []
    used_ocr = False

    for page_idx in range(len(doc)):
        page = doc[page_idx]
        page_num = page_idx + 1
        raw_blocks = page.get_text("blocks")
        page_text_blocks = [b for b in raw_blocks if b[6] == 0 and b[4].strip()]

        if not page_text_blocks:
            ocr_txt = clean_text(ocr_pdf_page(page))
            if ocr_txt:
                used_ocr = True
                blocks_out.append(PageBlock(page_number=page_num, text=ocr_txt, bbox=None))
            continue

        for x0, y0, x1, y1, txt, *_ in page_text_blocks:
            cleaned = clean_text(txt)
            if cleaned:
                blocks_out.append(
                    PageBlock(page_number=page_num, text=cleaned, bbox=[round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)])
                )

    page_count = len(doc)
    doc.close()
    if not blocks_out:
        raise PermanentDocumentError("No readable text was found in this document.")
    return page_count, blocks_out, used_ocr