"""Odczyt przekazanego alertu e-mail: linki portali, wycinek oferty i potwierdzenie przekazywania.

Pełna treść wiadomości nie jest zapisywana. Zostają wyłącznie pola potrzebne do oceny ogłoszenia
albo kod i link potwierdzenia przekazywania.
"""

from __future__ import annotations

import hashlib
import re
from html import unescape
from urllib.parse import parse_qs, unquote, urljoin, urlparse, urlunparse

from app.listings import (
    PORTAL_HOST_RE,
    URL_FIND_RE,
    extract_area_m2,
    extract_location,
    extract_price_pln,
    extract_teryt,
    html_to_text,
    parse_listing_text,
)

INBOUND_MAX_CHARS = 800_000
INBOUND_MAX_LISTINGS = 12
TRACKING_QUERY_KEYS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "ref",
    "referrer",
}
UNWRAP_QUERY_KEYS = (
    "url",
    "u",
    "redirect",
    "redirect_url",
    "redirect_uri",
    "target",
    "dest",
    "destination",
    "link",
    "r",
    "q",
    "goto",
    "out",
    "to",
)
SKIP_PATH_MARKERS = (
    "/unsubscribe",
    "/wypisz",
    "/rezygnacja",
    "/privacy",
    "/polityka",
    "/konto",
    "/login",
    "/logowanie",
    "/static/",
    "/images/",
    "/img/",
)
CONFIRM_MARKERS = (
    "forwarding confirmation",
    "gmail forwarding",
    "potwierdzenie przekazywania",
    "potwierdz przekazywanie",
    "potwierdź przekazywanie",
    "confirm forwarding",
    "confirmation code",
    "kod potwierdzajacy",
    "kod potwierdzający",
    "kod weryfikacyjny przekazywania",
)
CONFIRM_URL_HOSTS = (
    "mail.google.com",
    "mail-settings.google.com",
    "accounts.google.com",
    "poczta.interia.pl",
    "interia.pl",
    "poczta.onet.pl",
    "onet.pl",
    "poczta.wp.pl",
    "wp.pl",
    "o2.pl",
)
_HREF_RE = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.I)
_CODE_RE = re.compile(
    r"(?:confirmation code|kod(?:\s+potwierdzaj[aą]cy)?|kod weryfikacyjny)\s*[:\-]?\s*(\d{6,12})",
    re.I,
)
_BARE_CODE_RE = re.compile(r"\b(\d{8,12})\b")


def clip_email_bodies(html: str | None, text: str | None) -> tuple[str, str]:
    html_body = html or ""
    text_body = text or ""
    if len(html_body) > INBOUND_MAX_CHARS:
        html_body = html_body[:INBOUND_MAX_CHARS]
    remain = max(0, INBOUND_MAX_CHARS - len(html_body))
    if len(text_body) > remain:
        text_body = text_body[:remain]
    return html_body, text_body


def email_plain_text(*, html: str | None, text: str | None, subject: str | None = None) -> str:
    html_body, text_body = clip_email_bodies(html, text)
    parts = []
    if subject:
        parts.append(subject.strip())
    if text_body.strip():
        parts.append(text_body)
    if html_body.strip():
        parts.append(html_to_text(html_body))
    return "\n".join(part for part in parts if part).strip()


def is_portal_host(host: str | None) -> bool:
    value = (host or "").strip().lower().rstrip(".")
    return bool(value and PORTAL_HOST_RE.search(value))


def portal_name(url: str | None) -> str | None:
    host = (urlparse(url or "").hostname or "").lower()
    match = PORTAL_HOST_RE.search(host)
    if not match:
        return None
    label = match.group(1).split(".")[0]
    names = {
        "olx": "OLX",
        "otodom": "Otodom",
        "gratka": "Gratka",
        "morizon": "Morizon",
        "domiporta": "Domiporta",
        "adresowo": "Adresowo",
        "nieruchomosci-online": "Nieruchomości-online",
        "sprzedajemy": "Sprzedajemy",
    }
    return names.get(label, label)


def unwrap_tracking_url(url: str, *, depth: int = 0) -> str:
    raw = unescape((url or "").strip())
    if not raw or depth > 3:
        return raw
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        return raw
    query = parse_qs(parsed.query, keep_blank_values=False)
    for key in UNWRAP_QUERY_KEYS:
        values = query.get(key) or query.get(key.upper()) or []
        for value in values:
            candidate = unquote(value or "").strip()
            if candidate.startswith("http://") or candidate.startswith("https://"):
                nested = unwrap_tracking_url(candidate, depth=depth + 1)
                host = urlparse(nested).hostname
                if is_portal_host(host) or depth == 0:
                    return nested
    return raw


def canonicalize_listing_url(url: str) -> str:
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    query_pairs = []
    for key, values in parse_qs(parsed.query, keep_blank_values=False).items():
        if key.lower() in TRACKING_QUERY_KEYS or key.lower().startswith("utm_"):
            continue
        for value in values:
            query_pairs.append(f"{key}={value}")
    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    query = "&".join(query_pairs)
    return urlunparse(("https" if parsed.scheme == "http" else parsed.scheme, host, path, "", query, ""))


def listing_canonical_key(url: str | None, parsed: dict | None = None) -> str | None:
    if url:
        canonical = canonicalize_listing_url(unwrap_tracking_url(url))
        if canonical:
            return canonical
    item = parsed or {}
    bits = [
        str(item.get("title") or "").strip().lower(),
        str(item.get("price_pln") or ""),
        str(item.get("area_m2") or ""),
        str(item.get("location_text") or "").strip().lower(),
    ]
    blob = "|".join(bits).strip("|")
    if not blob:
        return None
    return "snippet:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def extract_listing_urls(*, html: str | None, text: str | None) -> list[str]:
    html_body, text_body = clip_email_bodies(html, text)
    found: list[str] = []
    seen: set[str] = set()
    candidates: list[str] = []
    for match in _HREF_RE.finditer(html_body):
        candidates.append(match.group(1))
    blob = "\n".join(part for part in (text_body, html_to_text(html_body) if html_body else "") if part)
    for match in URL_FIND_RE.finditer(blob):
        candidates.append(match.group(0).rstrip(").,;]"))
    for raw in candidates:
        cleaned = unescape(raw.strip())
        if cleaned.startswith("//"):
            cleaned = "https:" + cleaned
        unwrapped = unwrap_tracking_url(cleaned)
        parsed = urlparse(unwrapped)
        if parsed.scheme not in {"http", "https"}:
            continue
        host = (parsed.hostname or "").lower()
        if not is_portal_host(host) and not _looks_like_tracker(host, parsed.path):
            continue
        if _should_skip_url(unwrapped):
            continue
        key = canonicalize_listing_url(unwrapped) if is_portal_host(host) else unwrapped
        if key in seen:
            continue
        seen.add(key)
        found.append(unwrapped)
        if len(found) >= INBOUND_MAX_LISTINGS:
            break
    return found


def snippet_for_url(plain: str, url: str) -> str:
    blob = plain or ""
    if not blob:
        return ""
    needle = url
    index = blob.find(needle)
    if index < 0:
        path = urlparse(url).path
        index = blob.find(path) if path and path != "/" else -1
        needle = path if index >= 0 else needle
    if index < 0:
        return blob[:1200]
    start = max(0, index - 500)
    end = min(len(blob), index + len(needle) + 500)
    return blob[start:end].strip()


def parse_listing_from_email_snippet(snippet: str, *, source_url: str | None, title: str | None = None) -> dict:
    parsed = parse_listing_text(snippet, source_url=source_url, title=title)
    if parsed.get("price_pln") is None:
        parsed["price_pln"] = extract_price_pln(snippet)
    if parsed.get("area_m2") is None:
        parsed["area_m2"] = extract_area_m2(snippet)
    if parsed.get("teryt") is None:
        parsed["teryt"] = extract_teryt(snippet)
    if not parsed.get("location_text"):
        location = extract_location(snippet)
        parsed["location_text"] = location["location_text"]
        parsed["gmina"] = parsed.get("gmina") or location["gmina"]
        parsed["powiat"] = parsed.get("powiat") or location["powiat"]
        parsed["miejscowosc"] = parsed.get("miejscowosc") or location["miejscowosc"]
    if parsed.get("price_pln") is not None and parsed.get("area_m2"):
        parsed["price_per_m2"] = round(float(parsed["price_pln"]) / float(parsed["area_m2"]), 2)
    parsed["source_url"] = source_url or parsed.get("source_url")
    parsed["fetched"] = False
    return parsed


def detect_forwarding_confirmation(*, subject: str | None, text: str | None, html: str | None) -> dict | None:
    plain = email_plain_text(html=html, text=text, subject=subject)
    folded = _fold(plain)
    if not any(_fold(marker) in folded for marker in CONFIRM_MARKERS):
        return None
    code = None
    match = _CODE_RE.search(plain)
    if match:
        code = match.group(1)
    elif "gmail" in folded or "google" in folded:
        bare = _BARE_CODE_RE.search(plain)
        if bare:
            code = bare.group(1)
    url = _confirmation_url(html, text)
    provider = _confirmation_provider(folded, url)
    if not code and not url:
        return None
    return {
        "provider": provider,
        "confirmation_code": code,
        "confirmation_url": url,
        "subject": (subject or "").strip()[:180] or None,
    }


def mailbox_instructions() -> list[dict[str, str]]:
    return [
        {
            "portal": "OLX",
            "steps": (
                "Na OLX zapisuje się wyszukiwanie działek i włącza powiadomienia e-mail. "
                "W skrzynce ustawia się filtr, który przekazuje te wiadomości na adres odbiorczy w Radarze Gruntów."
            ),
        },
        {
            "portal": "Otodom",
            "steps": (
                "Na Otodom zapisuje się wyszukiwanie i włącza alert e-mail o nowych ogłoszeniach. "
                "Filtr w Gmailu, Interii albo Onecie przekazuje te alerty na adres odbiorczy w Radarze Gruntów."
            ),
        },
        {
            "portal": "Gratka",
            "steps": (
                "Na Gratce włącza się powiadomienia o nowych działkach. "
                "Wiadomości z alertu przekazuje się filtrem na osobny adres w Radarze Gruntów."
            ),
        },
        {
            "portal": "Morizon",
            "steps": (
                "Na Morizonie zapisuje się obserwowane wyszukiwanie z alertem e-mail. "
                "Filtr skrzynki przekazuje te wiadomości na adres odbiorczy w Radarze Gruntów."
            ),
        },
        {
            "portal": "Domiporta",
            "steps": (
                "Na Domiporcie włącza się powiadomienia e-mail o nowych ofertach działek. "
                "Alerty przekazuje się automatycznie na adres w Radarze Gruntów."
            ),
        },
        {
            "portal": "Adresowo",
            "steps": (
                "Na Adresowo zapisuje się wyszukiwanie i włącza alert e-mail. "
                "Filtr skrzynki przekazuje te wiadomości na adres odbiorczy w Radarze Gruntów."
            ),
        },
        {
            "portal": "Nieruchomości-online",
            "steps": (
                "Na Nieruchomości-online włącza się powiadomienia o nowych ogłoszeniach działek. "
                "Alerty przekazuje się filtrem na adres w Radarze Gruntów."
            ),
        },
        {
            "portal": "Gmail",
            "steps": (
                "W Gmailu: Ustawienia → Przekazywanie i POP/IMAP → Dodaj adres przekazywania. "
                "Wkleja się adres z Radaru Gruntów. Gmail wyśle kod i link potwierdzenia — pojawią się w tym panelu. "
                "Potem filtr: Od zawiera olx.pl albo otodom.pl, czynność Przekaż do adresu w Radarze Gruntów."
            ),
        },
        {
            "portal": "Interia",
            "steps": (
                "W Interii: Ustawienia → Filtry wiadomości. Warunek: nadawca zawiera olx albo otodom. "
                "Czynność: przekaż na adres odbiorczy w Radarze Gruntów. Jeśli Interia wyśle potwierdzenie, kod albo link pojawi się w panelu."
            ),
        },
        {
            "portal": "Onet",
            "steps": (
                "W Onecie: Ustawienia → Filtry. Nadawca zawiera nazwę portalu. "
                "Akcja: przekaż do adresu w Radarze Gruntów. Kod potwierdzenia, jeśli przyjdzie, będzie widoczny w panelu."
            ),
        },
    ]


def _looks_like_tracker(host: str, path: str) -> bool:
    value = (host or "").lower()
    if not value:
        return False
    markers = (
        "click.",
        "links.",
        "link.",
        "email.",
        "mail.",
        "track.",
        "tracking.",
        "redirect.",
        "go.",
        "e.olx",
        "e.otodom",
    )
    if any(marker in value for marker in markers):
        return True
    lowered = (path or "").lower()
    return any(token in lowered for token in ("/click", "/track", "/redirect", "/ls/click"))


def _should_skip_url(url: str) -> bool:
    parsed = urlparse(url)
    path = (parsed.path or "").lower()
    if any(marker in path for marker in SKIP_PATH_MARKERS):
        return True
    host = (parsed.hostname or "").lower()
    if host.endswith("radargruntow.pl"):
        return True
    return False


def _confirmation_url(html: str | None, text: str | None) -> str | None:
    candidates: list[str] = []
    for match in _HREF_RE.finditer(html or ""):
        candidates.append(unescape(match.group(1).strip()))
    for match in URL_FIND_RE.finditer(text or ""):
        candidates.append(match.group(0).rstrip(").,;]"))
    for raw in candidates:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        if any(host == item or host.endswith("." + item) for item in CONFIRM_URL_HOSTS):
            path = (parsed.path or "").lower()
            query = (parsed.query or "").lower()
            blob = path + "?" + query + raw.lower()
            if any(token in blob for token in ("confirm", "forward", "vf-", "potwierdz", "przekaz")):
                return raw
            if "mail.google.com" in host or "mail-settings.google.com" in host:
                return raw
    return None


def _confirmation_provider(folded: str, url: str | None) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    if "google" in folded or "gmail" in folded or "google" in host:
        return "gmail"
    if "interia" in folded or "interia" in host:
        return "interia"
    if "onet" in folded or "onet" in host:
        return "onet"
    if "wp.pl" in host or "o2.pl" in host:
        return "wp"
    return "inne"


def _fold(value: str) -> str:
    table = str.maketrans("ąćęłńóśźż", "acelnoszz")
    return (value or "").lower().translate(table)
