from dataclasses import dataclass
import tiktoken
from app.workers.parsers.pdf import PageBlock

_enc = tiktoken.get_encoding("cl100k_base")


@dataclass
class TextChunk:
    text: str
    page_number: int
    position: int
    token_count: int
    bbox: list[list[float]]


def count_tokens(text: str) -> int:
    return len(_enc.encode(text))


def chunk_blocks(blocks: list[PageBlock], target_tokens: int = 400, overlap_tokens: int = 50) -> list[TextChunk]:
    chunks: list[TextChunk] = []
    buf_texts: list[str] = []
    buf_boxes: list[list[float]] = []
    buf_tokens = 0
    current_page = blocks[0].page_number if blocks else 1
    pos = 0

    for block in blocks:
        b_tokens = count_tokens(block.text)
        if buf_texts and (buf_tokens + b_tokens > target_tokens or block.page_number != current_page):
            joined = "\n\n".join(buf_texts)
            chunks.append(
                TextChunk(
                    text=joined,
                    page_number=current_page,
                    position=pos,
                    token_count=buf_tokens,
                    bbox=list(buf_boxes),
                )
            )
            pos += 1
            if block.page_number == current_page and buf_texts:
                tail = buf_texts[-1]
                tail_tok = count_tokens(tail)
                if tail_tok <= overlap_tokens * 2:
                    buf_texts = [tail]
                    buf_boxes = [buf_boxes[-1]] if buf_boxes else []
                    buf_tokens = tail_tok
                else:
                    buf_texts, buf_boxes, buf_tokens = [], [], 0
            else:
                buf_texts, buf_boxes, buf_tokens = [], [], 0

        current_page = block.page_number
        buf_texts.append(block.text)
        if block.bbox:
            buf_boxes.append(block.bbox)
        buf_tokens += b_tokens

    if buf_texts:
        chunks.append(
            TextChunk(
                text="\n\n".join(buf_texts),
                page_number=current_page,
                position=pos,
                token_count=buf_tokens,
                bbox=list(buf_boxes),
            )
        )
    return chunks