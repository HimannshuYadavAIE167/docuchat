import ipaddress
import socket
import urllib.parse
import httpx
from bs4 import BeautifulSoup
from app.workers.parsers.pdf import PageBlock, PermanentDocumentError, clean_text


def _assert_public_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise PermanentDocumentError("Only valid http:// or https:// URLs are supported.")
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except socket.gaierror as exc:
        raise PermanentDocumentError("Could not resolve the provided URL hostname.") from exc

    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise PermanentDocumentError("Private or local network URLs are blocked.")


def parse_web_bytes(raw: bytes) -> tuple[int, list[PageBlock]]:
    soup = BeautifulSoup(raw.decode("utf-8", errors="replace"), "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside", "noscript"]):
        tag.decompose()

    blocks: list[PageBlock] = []
    for el in soup.find_all(["h1", "h2", "h3", "p", "li", "td"]):
        txt = clean_text(el.get_text(" ", strip=True))
        if len(txt) >= 25:
            blocks.append(PageBlock(page_number=1, text=txt, bbox=None))

    if not blocks:
        raise PermanentDocumentError("No readable article text could be extracted from this web page.")
    return 1, blocks


def fetch_web_url(url: str) -> bytes:
    _assert_public_url(url)
    with httpx.Client(follow_redirects=True, timeout=20.0, headers={"User-Agent": "DocuChatBot/1.0"}) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.content