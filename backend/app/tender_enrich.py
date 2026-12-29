"""Uzupełnienie ogłoszenia z karty szczegółów i załącznika.

Cena, powierzchnia, obręb i numer działki są brane tylko z odczytanego tekstu.
Skan PDF bez warstwy tekstowej zostaje bez tych pól.
"""

from __future__ import annotations

import hashlib
import io
import re
import threading
import time
import zipfile
from urllib.parse import urljoin, urlparse

PRICE_LABEL_RE = re.compile(
    r"cena\s+wywoławcza|cena\s+wywolawcza|cena\s+wywołania|cena\s+wywolania",
    re.IGNORECASE,
)
SPACE = r"[ \u00a0\u202f\u2009]"
AMOUNT_RE = re.compile(
    rf"(?<![\d,.])(\d{{1,3}}(?:{SPACE}\d{{3}})+(?:[.,]\d{{1,2}})?|\d{{1,3}}(?:\.\d{{3}})+(?:,\d{{1,2}})?|\d+(?:[.,]\d{{1,2}})?)"
    rf"\s*(?:zł|zl|pln|złotych|zlotych)\b",
    re.IGNORECASE,
)
PARCEL_RE = re.compile(
    r"(?:działk\w*|dzialk\w*)(?:\s+[A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż\.]+){0,4}\s*nr\.?\s*(\d+(?:/\d+)?)"
    r"|(?:nr\.?\s*)?ew\.?\s*(\d+(?:/\d+)?)"
    r"|(?:^|\s)dz\.\s*(\d+(?:/\d+)?)",
    re.IGNORECASE,
)
PARCEL_LIST_RE = re.compile(r"\b(\d+(?:/\d+)?)\b")
OBREB_RE = re.compile(
    r"(?:obręb(?:u|ie)?|obreb(?:u|ie)?|obr\.)\s+(?:\d{1,4}\s+)?([A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż0-9][A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż0-9\- ]{1,40})",
    re.IGNORECASE,
)
GMINA_RE = re.compile(
    r"(?:gminie|gmina|gm\.)\s+([A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż\-]+(?:\s+[A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż\-]+)?)",
    re.IGNORECASE,
)
KW_RE = re.compile(r"\b[A-Z]{2}\d[A-Z]/\d{8}/\d\b")
POSTAL_PLACE_RE = re.compile(
    r"\b\d{2}-\d{3}\s+([A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż\-]+(?:\s+[A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż\-]+)?)"
)
ATTACH_RE = re.compile(
    r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)

_host_lock = threading.Lock()
_host_next: dict[str, float] = {}
HOST_DELAY_S = 0.7


def parse_pln_amount(raw: str) -> float | None:
    """Kwota w zł. Przecinek dziesiętny nie jest sklejany z częścią całkowitą."""
    text = (raw or "").replace("\u00a0", " ").replace("\u202f", " ").replace("\u2009", " ").strip()
    text = re.sub(r"\s+", "", text)
    if not text:
        return None
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            return None
    elif "," in text:
        left, _, right = text.partition(",")
        if not left.isdigit() or not right.isdigit() or len(right) > 2:
            return None
        text = left + "." + right
    elif text.count(".") > 1:
        parts = text.split(".")
        if not all(part.isdigit() for part in parts) or any(len(part) != 3 for part in parts[1:]):
            return None
        text = "".join(parts)
    elif "." in text:
        left, _, right = text.partition(".")
        if len(right) == 3 and left.isdigit():
            text = left + right
        elif right.isdigit() and len(right) <= 2:
            text = left + "." + right
        else:
            return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value <= 0:
        return None
    return round(value, 2)


def normalize_text(value: str) -> str:
    text = (value or "").replace("\u00a0", " ").replace("\u200b", "")
    return re.sub(r"\s+", " ", text).strip()


def extract_fields(text: str) -> dict:
    blob = normalize_text(text)
    price, price_note = _labeled_price(blob)
    parcels = _parcel_numbers(blob)
    return {
        "price_total": price,
        "price_note": price_note,
        "area_m2": None,  # filled by caller with the shared area parser
        "parcel_numbers": parcels,
        "parcel_number": parcels[0] if len(parcels) == 1 else None,
        "obreb": _obreb(blob),
        "gmina": _gmina(blob),
        "kw_number": _kw(blob),
        "location_text": _location(blob),
        "text": blob,
    }


def attachment_urls(page_html: str, page_url: str) -> list[str]:
    found = []
    seen = set()
    for href, raw in ATTACH_RE.findall(page_html or ""):
        label = normalize_text(re.sub(r"<[^>]+>", " ", raw)).lower()
        url = urljoin(page_url, href.replace("&amp;", "&"))
        path = urlparse(url).path.lower()
        interesting = (
            path.endswith((".pdf", ".doc", ".docx"))
            or "/attachment/" in path
            or "/attachments/download/" in path
        )
        if not interesting or url in seen or url.startswith("#"):
            continue
        if "pdf/11567" in path or path.endswith("/pdf"):
            continue
        seen.add(url)
        found.append(url)
    return found[:3]


def bytes_to_text(payload: bytes, content_type: str = "", url: str = "") -> tuple[str | None, str | None]:
    kind = (content_type or "").lower()
    path = urlparse(url).path.lower()
    if payload[:4] == b"%PDF" or "pdf" in kind or path.endswith(".pdf"):
        text = _pdf_text(payload)
        if not text:
            return None, "Załącznik PDF nie zawiera tekstu do odczytu."
        return text, None
    if payload[:2] == b"PK" or path.endswith(".docx") or "wordprocessingml" in kind:
        text = _docx_text(payload)
        if not text:
            return None, "Załącznik DOCX nie zawiera tekstu do odczytu."
        return text, None
    if path.endswith(".doc") or "msword" in kind:
        return None, "Załącznik DOC nie został odczytany."
    return None, None


def content_hash(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def wait_for_host(url: str) -> None:
    host = urlparse(url).netloc.lower()
    with _host_lock:
        now = time.monotonic()
        ready = _host_next.get(host, 0.0)
        delay = max(0.0, ready - now)
        _host_next[host] = max(now, ready) + HOST_DELAY_S
    if delay:
        time.sleep(delay)


def _labeled_price(blob: str) -> tuple[float | None, str | None]:
    label = PRICE_LABEL_RE.search(blob)
    window = blob[label.start(): label.start() + 180] if label else ""
    match = AMOUNT_RE.search(window) if window else None
    if not match:
        return None, None
    value = parse_pln_amount(match.group(1))
    if value is None:
        return None, None
    note = None
    around = window[match.end(): match.end() + 24].lower()
    if "netto" in around or "netto" in window.lower():
        note = "netto"
    elif "brutto" in around or "brutto" in window.lower():
        note = "brutto"
    return round(value, 2), note


def _parcel_numbers(blob: str) -> list[str]:
    found = []
    for match in PARCEL_RE.finditer(blob):
        number = match.group(1) or match.group(2) or match.group(3)
        if number and number != "0" and number not in found:
            found.append(number)
    # "nr ew. 281/2, nr ew. 282/2" is covered above. Also "działek nr 530, 558".
    group = re.search(
        r"dział(?:ek|ki)\s+nr\.?\s+((?:\d+(?:/\d+)?)(?:\s*,\s*\d+(?:/\d+)?)+)",
        blob,
        re.IGNORECASE,
    )
    if group:
        for number in PARCEL_LIST_RE.findall(group.group(1)):
            if number not in found:
                found.append(number)
    return found


def _obreb(blob: str) -> str | None:
    match = OBREB_RE.search(blob)
    if not match:
        return None
    name = re.split(r"\s+(?:gm\.?|gmina|gminie|dział|dzial|na|o|w|,)", match.group(1), maxsplit=1, flags=re.I)[0]
    name = " ".join(name.split()[:3]).strip(" .-")
    if not name or name.lower() in {"ewidencyjnym", "ewidencyjny"}:
        return None
    return name


def _gmina(blob: str) -> str | None:
    match = GMINA_RE.search(blob)
    if not match:
        return None
    name = match.group(1).strip(" .-")
    return name or None


def _kw(blob: str) -> str | None:
    match = KW_RE.search(blob)
    return match.group(0) if match else None


def _location(blob: str) -> str | None:
    match = POSTAL_PLACE_RE.search(blob)
    if match:
        return match.group(0)
    return None


def _pdf_text(payload: bytes) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(payload))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:
        return ""
    return normalize_text(text)


def _docx_text(payload: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            xml = archive.read("word/document.xml").decode("utf-8", "ignore")
    except Exception:
        return ""
    return normalize_text(re.sub(r"<[^>]+>", " ", xml))
