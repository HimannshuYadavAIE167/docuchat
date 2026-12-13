import io
import pymupdf
import pytesseract
from PIL import Image


def ocr_pdf_page(page: pymupdf.Page) -> str:
    pix = page.get_pixmap(dpi=200)
    img = Image.open(io.BytesIO(pix.tobytes("png")))
    return pytesseract.image_to_string(img).strip()