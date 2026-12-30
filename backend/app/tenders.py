"""Przetargi publiczne z KOWR, BIP gmin i powiatów oraz licytacji komorniczych.

Parser bierze tylko ogłoszenia, których tytuł albo karta mówią o sprzedaży działki,
gruntu albo nieruchomości gruntowej. Cena, termin, powierzchnia i TERYT trafiają
na listę wyłącznie wtedy, gdy są w odczytanym tekście. Dzierżawa, najem i lokale
są pomijane, chyba że przedmiotem jest grunt. Ogłoszeń z Otodom i OLX nie pobieramy.
"""

from __future__ import annotations

import html
import io
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Protocol
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

from app.tender_sources import SOURCES, enabled_sources, public_links
from app.teryt import gmina_names, is_mazowieckie_teryt, powiat_names, teryt_prefixes
from app.tender_enrich import (
    attachment_urls,
    bytes_to_text,
    content_hash,
    extract_fields,
    wait_for_host,
)

log = logging.getLogger(__name__)

KOWR_PAGE = "https://www.gov.pl/web/kowr/ot-warszawa2"
GROJEC_TENDERS = "https://bip.grojecmiasto.pl/wiadomosci/15329/przetargi_na_nieruchomosci"
GROJEC_LISTS = "https://bip.grojecmiasto.pl/struktura/1/3013/dokumenty/15330/lista/1"
TENDER_USER_AGENT = "Ar - Radar gruntow (+https://radargruntow.pl)"
TERYT_RE = re.compile(r"\b\d{6}_\d\.\d{4}\.\d+(?:/\d+)?\b")
PRICE_RE = re.compile(
    r"(?<![\d,])(\d{1,3}(?:[ \u00a0]\d{3})+(?:,\d{2})?|\d+,\d{2}|\d{4,})\s*(?:zł|pln)",
    re.IGNORECASE,
)
PRICE_PLAIN_RE = re.compile(r"(?<![\d,])(\d{1,3}(?:[ \u00a0]\d{3})*,\d{2})\s*zł", re.IGNORECASE)
ROW_SPLIT = re.compile(r"(?m)(?=^\d+\s+(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})\s+\d{2}:\d{2}\b)")
ROW_START = re.compile(r"^(\d+)\s+(\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})\s+(\d{2}:\d{2})\b(.*)$", re.S)
COUNTY_RE = re.compile(r"\b([A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż]+(?:ski|cki))\b")
NOTICE_RE = re.compile(r"\b[A-Z]{1,3}/\d{2,4}/[A-Z0-9]+/\d{4}\b")
ANCHOR_RE = re.compile(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.I | re.S)
AREA_PRICE_RE = re.compile(
    r"(\d+,\d+)\s+(\d{1,3}(?:[ \u00a0]\d{3})*,\d{2})\s*zł",
    re.IGNORECASE,
)
AREA_NUMBER = (
    r"\d{1,3}(?:[ \u00a0]\d{3})+(?:[.,]\d+)?"
    r"|\d{1,3}(?:\.\d{3})+,\d+"
    r"|\d+(?:[.,]\d+)?"
)
AREA_UNIT_RE = re.compile(
    rf"(?<![\d/.,])({AREA_NUMBER})"
    r"(?:"
    r"\s*(m(?:2|²)|m\.?\s*kw\.?|mkw\.?|ha|ar(?:y|ów|ow|ach|a)?)"
    r"|\s+(a)"
    r")"
    r"(?![A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż0-9/])",
    re.IGNORECASE,
)
MIN_LAND_AREA_M2 = 20.0
TARGET_TERYT_PREFIXES = teryt_prefixes()
POWIAT_IN_TEXT_RE = re.compile(
    r"\b(?:powiat|pow\.)\s+([A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż\-]+(?:\s+[A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż\-]+)?)",
    re.IGNORECASE,
)
MONTHS = {
    "stycznia": 1, "lutego": 2, "marca": 3, "kwietnia": 4, "maja": 5, "czerwca": 6,
    "lipca": 7, "sierpnia": 8, "września": 9, "wrzesnia": 9, "października": 10,
    "pazdziernika": 10, "listopada": 11, "grudnia": 12,
    "styczeń": 1, "luty": 2, "marzec": 3, "kwiecień": 4, "maj": 5, "czerwiec": 6,
    "lipiec": 7, "sierpień": 8, "wrzesień": 9, "październik": 10, "listopad": 11, "grudzień": 12,
}
TARGET_POWIATY = powiat_names()
TARGET_GMINY = gmina_names() | {"gora kalwaria", "prazmow", "grojec", "lomianki", "zoliborz"}

_CACHE_TTL = timedelta(hours=3)
_FETCH_TIMEOUT = float(os.environ.get("TENDERS_FETCH_TIMEOUT", "8"))
_OVERALL_BUDGET = float(os.environ.get("TENDERS_OVERALL_BUDGET", "90"))
_WORKERS = int(os.environ.get("TENDERS_WORKERS", "4"))
_BATCH_SIZE = int(os.environ.get("TENDERS_BATCH_SIZE", "6"))
_BATCH_PAUSE_S = float(os.environ.get("TENDERS_BATCH_PAUSE_S", "120"))
_START_DELAY_S = float(os.environ.get("TENDERS_START_DELAY_S", "30"))
_ENRICH_LIMIT = int(os.environ.get("TENDERS_ENRICH_LIMIT", "20"))
_MAX_BYTES = int(os.environ.get("TENDERS_MAX_BYTES", str(2 * 1024 * 1024)))
_BACKOFF_S = float(os.environ.get("TENDERS_BACKOFF_S", str(24 * 3600)))
_lock = threading.Lock()
_snapshot: dict | None = None
_refreshing = False
_robots: dict[str, RobotFileParser | None] = {}
_http_get_impl = None  # test hook
_backoff: dict[str, tuple[float, str]] = {}
_status_cache: dict | None = None
_pool: ThreadPoolExecutor | None = None
_http_client: httpx.Client | None = None
_host_locks: dict[str, threading.Lock] = {}
_host_locks_guard = threading.Lock()
_cycle_index = 0
_cycle_results: dict[str, dict] = {}
_rcn_lookup_impl = None  # test hook
_teryt_lookup_impl = None  # test hook
_detail_memory: dict[str, dict] = {}
_uldk_unreachable = False
_rcn_cache: dict[str, dict | None] = {}
_rcn_lock = threading.Lock()
RCN_NOTE_MISSING = "Brak danych do porównania z RCN"
OBREB_RE = re.compile(r"\bobr(?:ęb|eb|\.)\s+([^,;]+)", re.IGNORECASE)


class TenderProvider(Protocol):
    id: str
    name: str

    def fetch(self) -> list[dict]:
        """Zwróć ogłoszenia albo rzuć wyjątek, gdy źródło jest niedostępne."""


class SourceProvider:
    def __init__(self, source: dict):
        self.source = source
        self.id = source["id"]
        self.name = source["name"]
        self.url = source["url"]

    def fetch(self) -> list[dict]:
        return fetch_source(self.source)


class KowrScheduleProvider:
    id = "kowr-ot-warszawa"
    name = "KOWR OT Warszawa — harmonogram"

    def fetch(self) -> list[dict]:
        source = next(item for item in SOURCES if item["id"] == self.id)
        return fetch_source(source)


class BipLandSalesProvider:
    """Lista HTML. Zostawia tylko tytuły o sprzedaży działki albo gruntu."""

    def __init__(self, provider_id: str, name: str, url: str):
        self.id = provider_id
        self.name = name
        self.url = url

    def fetch(self) -> list[dict]:
        page = _get_text(self.url)
        return parse_bip_land_sales(page, page_url=self.url, source_name=self.name)


def _build_providers() -> list[TenderProvider]:
    providers: list[TenderProvider] = []
    for source in enabled_sources():
        if source["id"] == "kowr-ot-warszawa":
            providers.append(KowrScheduleProvider())
        elif source["id"] == "grojec-przetargi":
            providers.append(BipLandSalesProvider("bip-grojec-przetargi", source["name"], source["url"]))
        elif source["id"] == "grojec-wykazy":
            providers.append(BipLandSalesProvider("bip-grojec-wykazy", source["name"], source["url"]))
        else:
            providers.append(SourceProvider(source))
    return providers


PROVIDERS: list[TenderProvider] = _build_providers()
PUBLIC_LINKS = public_links()


def tender_status(
    scope: str | None = None,
    only_opportunities: bool = False,
    min_discount: float | None = None,
) -> dict:
    snapshot = _cached_snapshot()
    if snapshot is None:
        if os.environ.get("TENDERS_BACKGROUND", "1") == "0":
            snapshot = refresh_tenders(wait=True)
        else:
            _refresh_in_background()
            snapshot = _pending_snapshot()
    return _scoped_snapshot(
        snapshot,
        scope,
        only_opportunities=only_opportunities,
        min_discount=min_discount,
    )


def start_tender_refresh() -> None:
    if os.environ.get("TENDERS_BACKGROUND", "1") == "0":
        return
    thread = threading.Thread(target=_background_loop, name="tenders-refresh", daemon=True)
    thread.start()


def refresh_tenders(*, wait: bool = True) -> dict:
    global _refreshing, _snapshot
    with _lock:
        if _refreshing:
            return _snapshot or _pending_snapshot()
        _refreshing = True
    try:
        snapshot = _collect()
        with _lock:
            _snapshot = snapshot
        try:
            from app.tender_notify import notify_tender_opportunities

            notify_tender_opportunities(snapshot.get("items") or [])
        except Exception as exc:
            log.warning("Alerty okazji z przetargów nie wyszły: %s", exc)
        return snapshot
    finally:
        with _lock:
            _refreshing = False


def reset_tender_cache() -> None:
    global _snapshot, _status_cache, _cycle_index
    with _lock:
        _snapshot = None
        _status_cache = None
        _cycle_index = 0
        _cycle_results.clear()
    _robots.clear()
    _backoff.clear()
    with _rcn_lock:
        _rcn_cache.clear()


def fetch_source(source: dict) -> list[dict]:
    platform = source.get("platform") or "html"
    url = source["url"]
    name = source["name"]
    if platform == "kowr":
        page = _get_text(KOWR_PAGE)
        pdf_url = harmonogram_pdf_url(page, KOWR_PAGE)
        if not pdf_url:
            raise RuntimeError("Na stronie OT Warszawa nie ma linku do aktualnego harmonogramu PDF.")
        text = pdf_text(_get_bytes(pdf_url))
        items = parse_kowr_schedule(text, source_url=pdf_url, source_name=name)
        return [_decorate(item, source, default_kind="przetarg") for item in items]
    if platform == "rss":
        payload = _get_text(url)
        return parse_rss_land_sales(payload, page_url=url, source=source)
    if platform == "spa":
        menu_id = source.get("menu_id")
        if menu_id:
            api = urljoin(url, f"/api/menu/{menu_id}/articles?limit=40&offset=0")
            payload = _get_text(api)
            return parse_spa_articles(payload, page_url=url, source=source)
        page = _get_text(url)
        if _looks_like_spa_shell(page):
            raise RuntimeError("BIP oddał pustą powłokę JavaScript, bez listy ogłoszeń.")
        return parse_bip_land_sales(page, page_url=url, source_name=name, source=source)
    if platform == "konstancin":
        page = _get_text(url)
        return parse_konstancin_tables(page, page_url=url, source=source)
    if platform == "eto":
        page = _get_text(url)
        return parse_eto_announcements(page, page_url=url, source=source)
    if platform == "amw":
        page = _get_text(url)
        return parse_amw_cards(page, page_url=url, source=source)
    if platform == "pkp":
        page = _get_text(url)
        return parse_pkp_cards(page, page_url=url, source=source)
    if platform == "komornik":
        page = _get_text(url)
        items = parse_komornik_cards(page, page_url=url, source=source)
        if not items and _looks_like_spa_shell(page):
            raise RuntimeError("Portal licytacji nie oddał kart w HTML.")
        return items
    if platform == "gov_list":
        page = _get_text(url)
        return parse_bip_land_sales(page, page_url=url, source_name=name, source=source)
    page = _get_text(url)
    if _looks_like_spa_shell(page):
        raise RuntimeError("Strona oddała pustą powłokę JavaScript, bez listy ogłoszeń.")
    items = parse_bip_land_sales(page, page_url=url, source_name=name, source=source)
    items.extend(parse_html_headings(page, page_url=url, source=source))
    return _dedupe(items)


def harmonogram_pdf_url(page_html: str, page_url: str) -> str | None:
    for href, text in _anchors(page_html):
        plain = _plain(text).lower()
        if "harmonogram" in plain and "/attachment/" in href:
            return urljoin(page_url, href)
    return None


def parse_kowr_schedule(text: str, *, source_url: str, source_name: str) -> list[dict]:
    """Wiersze sprzedaży z tekstu harmonogramu. Dzierżawy i wiersze bez ceny w zł pomijam."""
    items = []
    seen = set()
    for chunk in ROW_SPLIT.split(text or ""):
        chunk = chunk.strip()
        if not chunk:
            continue
        match = ROW_START.match(chunk)
        if not match:
            continue
        flat = re.sub(r"\s+", " ", chunk)
        if not re.search(r"\bsprzedaż\b", flat, re.IGNORECASE):
            continue
        price = _price_pln(flat)
        if price is None:
            continue
        day, clock = _normalize_day(match.group(2)), match.group(3)
        tail = match.group(4)
        county_match = COUNTY_RE.search(tail)
        county = county_match.group(1) if county_match else None
        detail = ""
        if county_match:
            after = tail[county_match.end():]
            sale = re.search(r"\bsprzedaż\b", after, re.IGNORECASE)
            detail = (after[: sale.start()] if sale else after).strip(" ,")
            detail = re.sub(r"\s+", " ", detail)
        notice = NOTICE_RE.search(flat)
        notice_id = notice.group(0) if notice else None
        title_bits = ["Sprzedaż KOWR"]
        if county:
            title_bits.append(f"powiat {county}")
        if detail:
            title_bits.append(detail)
        elif notice_id:
            title_bits.append(notice_id)
        title = ", ".join(title_bits)
        key = (day, clock, title, price)
        if key in seen:
            continue
        seen.add(key)
        items.append(
            {
                "title": title,
                "url": source_url,
                "source_name": source_name,
                "price_total": price,
                "area_m2": _area_before_price(flat) or _area_m2(flat),
                "teryt": _teryt(flat),
                "deadline": f"{day} {clock}",
                "county": county,
                "kind": "przetarg",
            }
        )
    return items


def parse_bip_land_sales(
    page_html: str,
    *,
    page_url: str,
    source_name: str,
    source: dict | None = None,
) -> list[dict]:
    items = []
    seen = set()
    for href, raw in _anchors(page_html):
        title = _plain(raw)
        if not _is_land_sale(title):
            continue
        url = urljoin(page_url, href)
        if not _allowed_item_url(url) or url in seen:
            continue
        seen.add(url)
        items.append(_item_from_text(title, url, source_name, source, extra=title))
    return items


def parse_html_headings(page_html: str, *, page_url: str, source: dict) -> list[dict]:
    items = []
    for match in re.finditer(r"<h[1-3]\b[^>]*>(.*?)</h[1-3]>", page_html or "", re.I | re.S):
        title = _plain(match.group(1))
        if not _is_land_sale(title):
            continue
        items.append(_item_from_text(title, page_url, source["name"], source, extra=title))
    return items


def parse_rss_land_sales(payload: str, *, page_url: str, source: dict) -> list[dict]:
    items = []
    blocks = re.findall(r"<item\b[^>]*>(.*?)</item>", payload or "", re.I | re.S)
    if not blocks:
        blocks = re.findall(r"<entry\b[^>]*>(.*?)</entry>", payload or "", re.I | re.S)
    for block in blocks:
        title = _xml_text(block, "title")
        link = _xml_text(block, "link") or _xml_attr(block, "link", "href")
        description = _xml_text(block, "description") or _xml_text(block, "summary")
        blob = f"{title} {description}"
        if not _is_land_sale(blob):
            continue
        url = urljoin(page_url, link or page_url)
        if not _allowed_item_url(url):
            continue
        items.append(_item_from_text(title or _plain(description), url, source["name"], source, extra=blob))
    return items


def parse_spa_articles(payload: str, *, page_url: str, source: dict) -> list[dict]:
    import json

    data = json.loads(payload)
    items = []
    parsed = urlparse(page_url)
    origin = f"{parsed.scheme}://{parsed.netloc}/"
    for article in data.get("articles") or []:
        title = _spa_title(article)
        if not _is_land_sale(title):
            continue
        link = article.get("link") or ""
        url = urljoin(origin, link)
        if not _allowed_item_url(url):
            continue
        extra = title
        for field in article.get("aliasFields") or []:
            extra += " " + str(field.get("value") or "")
        published = _spa_published(article)
        if published and published < (datetime.now(timezone.utc).date() - timedelta(days=400)).isoformat():
            continue
        items.append(_item_from_text(title, url, source["name"], source, extra=extra))
    return items


def parse_konstancin_tables(page_html: str, *, page_url: str, source: dict) -> list[dict]:
    items = []
    tables = re.findall(r"<table\b[^>]*>(.*?)</table>", page_html or "", re.I | re.S)
    for table in tables:
        rows = {
            _plain(key).lower(): (val, _plain(val))
            for key, val in re.findall(r"<th\b[^>]*>(.*?)</th>\s*<td\b[^>]*>(.*?)</td>", table, re.I | re.S)
        }
        subject = rows.get("przetarg na", ("", ""))[1]
        kind_of = rows.get("rodzaj nieruchomości", ("", ""))[1]
        address_html, address = rows.get("adres nieruchomości", ("", ""))
        blob = f"{address} {subject} {kind_of}"
        if _is_local_only(subject) or "lokalu" in subject.lower() or "lokal " in subject.lower():
            continue
        if not _is_land_sale(blob) and not _is_land_sale(subject):
            continue
        href = None
        found = re.search(r'href="([^"]+)"', address_html or "")
        if found:
            href = urljoin(page_url, found.group(1))
        url = href if href and _allowed_item_url(href) else page_url
        price = _price_pln(rows.get("cena wywoławcza", ("", ""))[1] + " zł")
        deadline = _date_phrase(rows.get("data przetargu", ("", ""))[1])
        title = subject or address
        if address and address not in title:
            title = f"{title} — {address}"
        item = _item_from_text(title, url, source["name"], source, extra=blob)
        if price is not None:
            item["price_total"] = price
        if deadline:
            item["deadline"] = deadline
        items.append(item)
    if items:
        return items
    return parse_bip_land_sales(page_html, page_url=page_url, source_name=source["name"], source=source)


def parse_eto_announcements(page_html: str, *, page_url: str, source: dict) -> list[dict]:
    items = []
    blocks = re.split(r'<div class="box[^"]*announcement', page_html or "", flags=re.I)
    if len(blocks) <= 1:
        return parse_bip_land_sales(page_html, page_url=page_url, source_name=source["name"], source=source)
    for block in blocks[1:]:
        heading = re.search(r"<h3\b[^>]*>(.*?)</h3>", block, re.I | re.S)
        title = _plain(heading.group(1) if heading else "")
        if not _is_land_sale(title):
            continue
        href = re.search(r'href="([^"]+)"', block)
        url = urljoin(page_url, href.group(1)) if href else page_url
        if not _allowed_item_url(url):
            continue
        items.append(_item_from_text(title, url, source["name"], source, extra=title + " " + _plain(block)[:500]))
    return items


def parse_amw_cards(page_html: str, *, page_url: str, source: dict) -> list[dict]:
    items = []
    chunks = re.split(r"<h2\b[^>]*>", page_html or "", flags=re.I)
    for chunk in chunks[1:]:
        title = _plain(chunk.split("</h2>", 1)[0])
        text = _plain(chunk[:2500])
        blob = f"{title} {text}"
        if not re.search(r"\bsprzedaż\b", blob, re.I):
            continue
        if "mazowieckie" not in blob.lower() and "warszawa" not in blob.lower():
            continue
        if _is_lease(blob) or _is_local_only(blob):
            continue
        if not _is_land_sale(blob) and not re.search(r"\bdz\.\s*\d", blob, re.I):
            continue
        href = re.search(r'href="([^"]+)"', chunk)
        url = urljoin(page_url, href.group(1)) if href else page_url
        if not _allowed_item_url(url):
            url = page_url
        item = _item_from_text(title or blob[:180], url, source["name"], source, extra=blob)
        items.append(item)
    return items


def parse_pkp_cards(page_html: str, *, page_url: str, source: dict) -> list[dict]:
    items = []
    text = page_html or ""
    parts = re.split(r"(?i)Nazwa:", text)
    for part in parts[1:]:
        plain = _plain("Nazwa:" + part[:1200])
        if "mazowieckie" not in plain.lower():
            continue
        name_match = re.search(r"Nazwa:\s*(.+?)(?:Data ogłoszenia|Termin|$)", plain)
        title = (name_match.group(1).strip() if name_match else plain[:180])
        landish = any(word in (title + " " + plain).lower() for word in ("dział", "grunt", "nieruchomo"))
        if not landish or _is_lease(plain) or _is_local_only(title):
            continue
        href = re.search(r'href="([^"]+)"', part)
        url = urljoin(page_url, href.group(1)) if href else page_url
        item = _item_from_text(title, url if _allowed_item_url(url) else page_url, source["name"], source, extra=plain)
        price = _price_pln(plain)
        if price is not None:
            item["price_total"] = price
        offer = re.search(r"Termin składania ofert:\s*(\d{4}-\d{2}-\d{2}|\d{1,2}[./]\d{1,2}[./]\d{4})", plain)
        deadline = _date_phrase(offer.group(1) if offer else plain)
        if deadline:
            item["deadline"] = deadline
        items.append(item)
    return items


def parse_komornik_cards(page_html: str, *, page_url: str, source: dict) -> list[dict]:
    cleaned = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", page_html or "", flags=re.I | re.S)
    cleaned = re.sub(r"<img\b[^>]*>", " ", cleaned, flags=re.I)
    items = []
    parsed_cards = re.findall(
        r'(<a href="(/licytacje/\d+/[^"]+)" class="auction" id="AT_AuctionCard_Card-\d+".*?</a>)',
        cleaned,
        re.S,
    )
    for part, href in parsed_cards:
        text = _plain(part)
        if not href:
            continue
        category_land = bool(re.search(r"\bgrunty\b", text, re.I))
        if not category_land and not _is_land_sale(text) and "działk" not in text.lower() and "grunt" not in text.lower():
            continue
        if _is_local_only(text) and not category_land:
            continue
        if "mazowieckie" not in text.lower() and not _mentions_target_area(text):
            continue
        url = urljoin("https://licytacje.komornik.pl/", href)
        title = _komornik_title(text) or href.rsplit("/", 1)[-1].replace("-", " ")
        item = _item_from_text(title, url, source["name"], source, extra=text)
        item["kind"] = "licytacja komornicza"
        item["location_text"] = text
        fields = extract_fields(text)
        if fields.get("gmina") and not item.get("gmina"):
            item["gmina"] = fields["gmina"]
        if fields.get("obreb"):
            item["obreb"] = fields["obreb"]
        if fields.get("parcel_numbers"):
            item["parcel_numbers"] = fields["parcel_numbers"]
        if fields.get("kw_number"):
            item["kw_number"] = fields["kw_number"]
        price = _price_pln(text)
        if price is not None:
            item["price_total"] = price
        start = re.search(r"Początek:\s*(\d{2}\.\d{2}\.\d{4})", text)
        deadline = _date_phrase(start.group(1) if start else text)
        if deadline:
            item["deadline"] = deadline
        items.append(item)
    return items


def pdf_text(payload: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(payload))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def classify_kind(title: str, *, source: dict | None = None, default: str | None = None) -> str:
    if source and source.get("platform") == "komornik":
        return "licytacja komornicza"
    text = (title or "").lower()
    if "wykaz" in text:
        return "wykaz"
    if default:
        return default
    return "przetarg"


def _collect() -> dict:
    started = time.monotonic()
    providers = list(PROVIDERS)
    results: dict[str, dict] = {}
    items: list[dict] = []
    errors: list[dict] = []
    timeout = max(1.0, _OVERALL_BUDGET)
    batch_size = max(1, _BATCH_SIZE)
    workers = max(1, min(_WORKERS, batch_size))
    pool = _worker_pool()
    for offset in range(0, len(providers), batch_size):
        if time.monotonic() - started > timeout:
            break
        batch = providers[offset: offset + batch_size]
        remaining = max(1.0, timeout - (time.monotonic() - started))
        futures = {pool.submit(_safe_fetch, provider): provider for provider in batch}
        try:
            for future in as_completed(futures, timeout=remaining):
                provider = futures[future]
                results[provider.id] = future.result()
        except TimeoutError:
            pass
    for provider in providers:
        if provider.id not in results:
            results[provider.id] = {
                "status": "error",
                "items": [],
                "error": "Przekroczono czas oczekiwania na źródło.",
                "checked_at": _now_iso(),
            }
    sources_status = []
    source_by_id = {item["id"]: item for item in SOURCES}
    # tests may replace PROVIDERS with objects that are not in SOURCES
    for provider in providers:
        row = results[provider.id]
        source = source_by_id.get(getattr(provider, "id", ""), {})
        url = getattr(provider, "url", None) or source.get("url") or ""
        status = row["status"]
        sources_status.append(
            {
                "id": provider.id,
                "name": provider.name,
                "url": url,
                "status": status,
                "items_count": len(row["items"]),
                "checked_at": row["checked_at"],
                "error": row.get("error"),
            }
        )
        if status == "error" or status == "blocked":
            errors.append({"id": provider.id, "name": provider.name, "error": row.get("error") or status})
        items.extend(row["items"])
    items = _dedupe(items)
    items = [item for item in items if _still_current(item)]
    items = _enrich_items(items)
    items = [_with_opportunity(item) for item in items]
    items.sort(key=lambda item: (item.get("deadline") is None, item.get("deadline") or "9999", item.get("title") or ""))
    checked_at = _now_iso()
    ok_count = sum(1 for row in sources_status if row["status"] in {"ok", "empty"})
    if items:
        message = (
            "Lista została odczytana z publicznych ogłoszeń. "
            "Cena, powierzchnia, termin i TERYT są tylko wtedy, gdy były w ogłoszeniu. "
            "Wykaz nie jest jeszcze przetargiem."
        )
        status = "ok"
    elif errors and ok_count == 0:
        message = (
            "Nie udało się pobrać ogłoszeń ze skonfigurowanych źródeł. "
            "Lista jest pusta — pozycje nie są uzupełniane z innych stron. Niżej są publiczne linki."
        )
        status = "empty"
    else:
        message = (
            "Podłączone strony nie miały ogłoszenia sprzedaży gruntu, które dałoby się odczytać. "
            "Lista jest pusta. Niżej są publiczne linki do BIP, KOWR i licytacji."
        )
        status = "empty"
    elapsed = round(time.monotonic() - started, 2)
    return {
        "status": status,
        "message": message,
        "links": PUBLIC_LINKS,
        "items": items,
        "errors": errors,
        "sources": sources_status,
        "sources_ok": ok_count,
        "sources_total": len(sources_status),
        "refreshed_at": checked_at,
        "refresh_seconds": elapsed,
        "how_to_extend": (
            "Źródła BIP gmin i starostw pochodzą z rejestru Mazowsza. Parser zwraca tylko pola odczytane z ogłoszenia: "
            "url, title, price_total, area_m2, teryt, deadline, source_name."
        ),
        "coverage": coverage_payload(),
    }


def coverage_payload() -> dict:
    global _status_cache
    if _status_cache is not None:
        return dict(_status_cache)
    payload = _build_coverage_payload()
    _status_cache = payload
    return dict(payload)


def _build_coverage_payload() -> dict:
    from app.bip_registry import coverage_report
    from app.teryt import registry_summary

    bip = coverage_report()
    from app.teryt import gminy as registry_gminy
    from app.teryt import starostwa as registry_starostwa

    enabled_gminy = set()
    enabled_starostwa = set()
    registered_gminy = set()
    registered_starostwa = set()
    for source in SOURCES:
        teryt = "".join(ch for ch in str(source.get("teryt_gmina") or "") if ch.isdigit())[:6]
        if source.get("gmina") and teryt:
            registered_gminy.add(teryt)
            if source.get("enabled", True):
                enabled_gminy.add(teryt)
        elif source.get("powiat") and not source.get("gmina"):
            registered_starostwa.add(str(source.get("powiat") or "").lower())
            if source.get("enabled", True):
                enabled_starostwa.add(str(source.get("powiat") or "").lower())
    gminy_total = len(registry_gminy())
    starostwa_total = len(registry_starostwa())
    bip.update(
        {
            "gminy_total": gminy_total,
            "gminy_active": len(enabled_gminy),
            "gminy_disabled": gminy_total - len(enabled_gminy),
            "gminy_registered": len(registered_gminy),
            "starostwa_total": starostwa_total,
            "starostwa_active": len(enabled_starostwa),
            "starostwa_disabled": starostwa_total - len(enabled_starostwa),
            "starostwa_registered": len(registered_starostwa),
        }
    )
    disabled = [
        {
            "id": item["id"],
            "name": item["name"],
            "url": item.get("url"),
            "reason": item.get("disabled_reason") or item.get("note"),
            "gmina": item.get("gmina"),
            "powiat": item.get("powiat"),
        }
        for item in SOURCES
        if not item.get("enabled", True)
    ]
    return {
        "region": registry_summary(),
        "bip": bip,
        "sources_registered": len(SOURCES),
        "sources_enabled": sum(1 for item in SOURCES if item.get("enabled", True)),
        "sources_disabled": len(disabled),
        "disabled": disabled[:80],
    }


def _pending_snapshot() -> dict:
    return {
        "status": "empty",
        "message": "Lista przetargów jest odświeżana w tle. Pozycje pojawią się po odczycie publicznych źródeł.",
        "links": PUBLIC_LINKS,
        "items": [],
        "errors": [],
        "sources": [],
        "sources_ok": 0,
        "sources_total": len(enabled_sources()),
        "refreshed_at": None,
        "refresh_seconds": 0,
        "coverage": coverage_payload(),
    }


def _safe_fetch(provider: TenderProvider) -> dict:
    checked = _now_iso()
    cached = _backoff_reason(provider.id)
    if cached:
        return {
            "status": "blocked",
            "items": [],
            "error": cached,
            "checked_at": checked,
        }
    try:
        items = provider.fetch() or []
        cleaned = []
        source = next((item for item in SOURCES if item["id"] == provider.id or item["name"] == provider.name), None)
        for item in items:
            if not item.get("url") or not item.get("title"):
                continue
            cleaned.append(_decorate(item, source or {"name": provider.name}, default_kind=item.get("kind")))
        status = "ok" if cleaned else "empty"
        _clear_backoff(provider.id)
        return {"status": status, "items": cleaned, "error": None, "checked_at": checked}
    except Exception as exc:
        text = str(exc)
        blocked = any(
            word in text.lower()
            for word in (
                "zablok",
                "403",
                "incapsula",
                "javascript",
                "cloudflare",
                "robots.txt",
                "certificate",
                "ssl",
                "nie odpowiedziało w czasie",
            )
        )
        if blocked:
            _remember_backoff(provider.id, text)
        log.info("Źródło przetargów %s: %s", provider.name, text)
        return {
            "status": "blocked" if blocked else "error",
            "items": [],
            "error": text,
            "checked_at": checked,
        }


def _decorate(item: dict, source: dict | None, default_kind: str | None = None) -> dict:
    source = source or {}
    title = item.get("title") or ""
    kind = item.get("kind") or classify_kind(title, source=source, default=default_kind)
    county = item.get("county") or item.get("powiat") or source.get("powiat")
    gmina = item.get("gmina") or source.get("gmina")
    decorated = {
        "title": title,
        "url": item.get("url"),
        "source_name": item.get("source_name") or source.get("name"),
        "price_total": item.get("price_total"),
        "area_m2": _plausible_area(item.get("area_m2")),
        "teryt": item.get("teryt"),
        "deadline": item.get("deadline"),
        "county": county,
        "powiat": county,
        "gmina": gmina,
        "kind": kind,
        "teryt_gmina": item.get("teryt_gmina") or source.get("teryt_gmina"),
        "source_id": source.get("id"),
        "source_powiat": source.get("powiat"),
        "source_gmina": source.get("gmina"),
        "location_text": item.get("location_text"),
        "obreb": item.get("obreb"),
        "parcel_numbers": item.get("parcel_numbers") or [],
        "parcels": item.get("parcels") or [],
        "kw_number": item.get("kw_number"),
        "price_note": item.get("price_note"),
        "enrichment_note": item.get("enrichment_note"),
        "in_target_area": False,
    }
    decorated["in_target_area"] = item_in_target_area(decorated)
    return decorated


def _item_from_text(title: str, url: str, source_name: str, source: dict | None, extra: str) -> dict:
    blob = extra or title
    return {
        "title": title,
        "url": url,
        "source_name": source_name,
        "price_total": _price_pln(blob),
        "area_m2": _area_m2(blob),
        "teryt": _teryt(blob),
        "deadline": _date_phrase(blob),
        "county": (source or {}).get("powiat"),
        "gmina": (source or {}).get("gmina"),
        "kind": classify_kind(title, source=source),
    }


def _is_land_sale(title: str) -> bool:
    text = (title or "").lower()
    if not text or _is_lease(text):
        return False
    if any(word in text for word in ("wynik", "lista osób", "unieważnien", "odwołan", "darowizn", "zamian", "użytkowanie wieczyste", "uzytkowanie wieczyste")):
        return False
    if _is_local_only(text):
        return False
    has_land = any(
        word in text
        for word in (
            "dział", "dzial", "grunt", "nieruchomości grunt", "nieruchomosci grunt",
            "nieruchomość niezabud", "nieruchomosc niezabud", "niezabudowanej nieruchomości",
            "niezabudowana nieruchomość", "niezabudowanej nieruchomosci",
        )
    )
    has_sale = any(word in text for word in ("sprzeda", "zbyc", "przetarg"))
    if has_land and has_sale:
        return True
    if "sprzedaż nieruchomości" in text or "sprzedaz nieruchomosci" in text:
        return "lokal" not in text
    if "wykaz nieruchomości" in text and ("sprzeda" in text or "zbyc" in text or "przetarg" in text):
        return "lokal" not in text
    return False


def _is_lease(text: str) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in ("dzierżaw", "dzierzaw", "wynajem", "wynaję", "najem", "najmu", "użyczen", "uzyczen"))


def _is_local_only(text: str) -> bool:
    lowered = text.lower()
    local = any(
        word in lowered
        for word in (
            "lokal mieszkal", "lokal użytkow", "lokal uzytkow", "lokalu mieszkal",
            "lokalu nr", "prawo do lokalu", "garaż", "garaz", "miejsca postoj",
        )
    )
    land = any(word in lowered for word in ("działk", "grunt", "nieruchomości grunt", "niezabud"))
    return local and not land


def _mentions_target_area(text: str) -> bool:
    lowered = (text or "").lower()
    folded = lowered.translate(str.maketrans("ąćęłńóśźż", "acelnoszz"))
    if "mazowieck" in folded:
        return True
    names = TARGET_GMINY | TARGET_POWIATY
    folded_names = {name.translate(str.maketrans("ąćęłńóśźż", "acelnoszz")) for name in names}
    if any(name in lowered for name in names) or any(name in folded for name in folded_names if len(name) >= 4):
        return True
    return False


def _komornik_in_target_area(text: str) -> bool:
    lowered = (text or "").lower()
    if _mentions_target_area(lowered):
        return True
    other = re.search(r"pow\.\s*([a-ząćęłńóśźż\-]+)", lowered)
    if other and other.group(1) not in TARGET_POWIATY:
        return False
    return "mazowieckie" in lowered


def _komornik_title(text: str) -> str | None:
    match = re.search(
        r"Opublikowano:\s*\d{2}\.\d{2}\.\d{4}\s+(.+?)\s+mazowieckie",
        text or "",
        re.I,
    )
    if match:
        return match.group(1).strip()
    return None


def _spa_published(article: dict) -> str | None:
    for field in article.get("columnFields") or []:
        value = str(field.get("value") or "")
        parsed = _date_phrase(value)
        if parsed:
            return parsed[:10]
    return None


def _spa_title(article: dict) -> str:
    for field in article.get("aliasFields") or []:
        if field.get("alias") == "title" and field.get("value"):
            return _plain(str(field["value"]))
    for field in article.get("columnFields") or []:
        value = _plain(str(field.get("value") or ""))
        if value and value != "":
            return value
    return ""


def _looks_like_spa_shell(page: str) -> bool:
    text = page or ""
    return 'id="root"' in text and "/static/js/main." in text and len(text) < 8000


def _allowed_item_url(url: str) -> bool:
    if not url.startswith("http://") and not url.startswith("https://"):
        return False
    return not _blocked_host(url)


def _blocked_host(url: str) -> bool:
    host = url.lower()
    return "otodom." in host or "olx." in host


def _teryt(text: str) -> str | None:
    match = TERYT_RE.search(text or "")
    return match.group(0) if match else None


def _price_pln(text: str) -> float | None:
    from app.tender_enrich import AMOUNT_RE, parse_pln_amount

    blob = text or ""
    match = AMOUNT_RE.search(blob)
    if not match:
        return None
    return parse_pln_amount(match.group(1))


def _area_before_price(text: str) -> float | None:
    match = AREA_PRICE_RE.search(text or "")
    if not match:
        return None
    hectares = float(match.group(1).replace(",", "."))
    if hectares <= 0 or hectares > 10000:
        return None
    return _plausible_area(hectares * 10000)


def _parse_pl_number(raw: str) -> float | None:
    text = (raw or "").replace("\u00a0", " ").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{1,3}(?: \d{3})+(?:,\d+)?", text):
        text = text.replace(" ", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d+", text):
        text = text.replace(".", "").replace(",", ".")
    elif "," in text and "." in text:
        return None
    else:
        text = text.replace(" ", "").replace(",", ".")
    try:
        value = float(text)
    except ValueError:
        return None
    return value


def _plausible_area(value: float | None) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number < MIN_LAND_AREA_M2 or number >= 10_000_000:
        return None
    return round(number, 1)


def _area_m2(text: str) -> float | None:
    blob = text or ""
    for match in AREA_UNIT_RE.finditer(blob):
        left = blob[max(0, match.start() - 12): match.start()].lower()
        if any(word in left for word in ("dom ", "domu", "lokal", "mieszk", "budyn")):
            continue
        unit = re.sub(r"[\s.]+", "", (match.group(2) or match.group(3) or "").lower())
        number = _parse_pl_number(match.group(1))
        if number is None or number <= 0:
            continue
        if unit in {"m2", "m²", "mkw", "mkw."} or unit.startswith("mkw"):
            area = number
        elif unit == "ha":
            area = number * 10000
        elif unit == "a" or unit.startswith("ar"):
            area = number * 100
        else:
            continue
        plausible = _plausible_area(area)
        if plausible is not None:
            return plausible
    return None


def _fold_place(value: str) -> str:
    return (value or "").strip().lower()


def _canonical_county(value: str) -> str:
    folded = _fold_place(value)
    if not folded:
        return ""
    if folded in TARGET_POWIATY or folded in {"warszawa", "m.st. warszawa"}:
        return folded
    first = folded.split()[0]
    if first in TARGET_POWIATY:
        return first
    return folded


def _county_from_text(text: str) -> str | None:
    match = POWIAT_IN_TEXT_RE.search(text or "")
    if not match:
        return None
    return _fold_place(match.group(1))


def _source_is_wide(item: dict) -> bool:
    return not item.get("source_powiat") and not item.get("source_gmina")


def item_in_target_area(item: dict) -> bool:
    """True when the listing is in województwo mazowieckie, or a local source left the place unknown."""
    blob = " ".join(
        str(item.get(key) or "")
        for key in ("title", "gmina", "powiat", "county", "teryt", "location_text", "obreb")
    )
    teryt = item.get("teryt") or _teryt(blob)
    if teryt and len(teryt) >= 2:
        return is_mazowieckie_teryt(teryt)
    county = _canonical_county(item.get("powiat") or item.get("county") or "")
    text_county = _canonical_county(_county_from_text(blob) or "")
    if text_county and text_county not in TARGET_POWIATY and text_county not in {"warszawa", "m.st. warszawa"}:
        return False
    if county and county not in TARGET_POWIATY and county not in {"warszawa", "m.st. warszawa"}:
        return False
    gmina = _fold_place(item.get("gmina") or "")
    if gmina and gmina in TARGET_GMINY:
        return True
    if county and county in TARGET_POWIATY:
        return True
    if text_county and text_county in TARGET_POWIATY:
        return True
    if _mentions_target_area(blob):
        return True
    if _source_is_wide(item):
        return False
    return True


def _empty_opportunity(price_per_m2: float | None = None) -> dict:
    return {
        "price_per_m2": price_per_m2,
        "rcn_median_per_m2": None,
        "rcn_transactions": None,
        "discount_pct": None,
        "is_opportunity": None,
        "rcn_basis_label": None,
        "rcn_note": RCN_NOTE_MISSING,
    }


def _needs_enrichment(item: dict) -> bool:
    if not item.get("in_target_area") and item.get("kind") != "licytacja komornicza":
        return False
    return (
        item.get("price_total") is None
        or item.get("area_m2") is None
        or not item.get("teryt")
    )


def _enrich_items(items: list[dict]) -> list[dict]:
    if os.environ.get("TENDERS_ENRICH", "1") == "0":
        return [_resolve_item_parcels(item) for item in items]
    pending = [item for item in items if _needs_enrichment(item)][: max(0, _ENRICH_LIMIT)]
    enriched_by_url = {}
    if pending:
        workers = min(3, len(pending))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_enrich_one, item): item.get("url") for item in pending}
            try:
                for future in as_completed(futures, timeout=150):
                    url = futures[future]
                    try:
                        enriched_by_url[url] = future.result(timeout=25)
                    except Exception as exc:
                        log.info("Nie uzupełniono ogłoszenia %s: %s", url, exc)
            except TimeoutError:
                log.info("Uzupełnianie ogłoszeń przerwano po limicie czasu.")
    result = []
    for item in items:
        updated = enriched_by_url.get(item.get("url"), item)
        updated = _resolve_item_parcels(updated)
        updated["in_target_area"] = item_in_target_area(updated)
        result.append(updated)
    return result


def _is_partial_sale(text: str) -> bool:
    return bool(
        re.search(
            r"częś[ćci]{1,2}\s+(?:nieruchomości|działki)|wydzielon\w+\s+częś|pow(?:\.|ierzchnia)\s+do\s+sprzedaży",
            text or "",
            re.IGNORECASE,
        )
    )


def _is_joint_sale(text: str) -> bool:
    return bool(
        re.search(
            r"obu\s+(?:nieruchomości|działek)|sprzedaż\s+obu|łącznie\s+w\s+jednym\s+przetargu|nieruchomości\s+łącznie",
            text or "",
            re.IGNORECASE,
        )
    )


def _subject_parcel_areas(text: str) -> dict[str, float]:
    found = {}
    pattern = re.compile(
        r"(?:dz\.?\s*)?(?:ew\.?\s*)?(\d+(?:/\d+)?)\s+o\s+powierzchni\s+(\d+(?:[.,]\d+)?)\s*(ha|m(?:2|²)|m\.?\s*kw\.?)",
        re.IGNORECASE,
    )
    for match in pattern.finditer(text or ""):
        area = _area_m2(f"{match.group(2)} {match.group(3)}")
        if area is not None:
            found[match.group(1)] = area
    return found


def _announcement_subject(title: str, text: str) -> str:
    """Zdanie o przedmiocie sprzedaży, bez bocznych linków do innych ogłoszeń."""
    match = re.search(
        r"ogłasza.{0,1800}?(?:cena wywoławcza|zwanych dalej|wysokość wadium)",
        text or "",
        re.IGNORECASE | re.DOTALL,
    )
    if match:
        subject = match.group(0)
    else:
        start = re.search(r"ogłasza", text or "", re.IGNORECASE)
        subject = (text or "")[start.start(): start.start() + 1800] if start else ""
    return f"{title or ''} {subject}".strip()


def _sold_area_m2(title: str, text: str) -> float | None:
    """Powierzchnia sprzedawanej części albo suma działek wskazanych w przedmiocie sprzedaży."""
    subject = _announcement_subject(title, text)
    areas = _subject_parcel_areas(subject)
    partial = _is_partial_sale(f"{title or ''} {subject}")
    joint = _is_joint_sale(f"{title or ''} {text or ''}") or len(areas) >= 2
    if len(areas) == 1:
        return next(iter(areas.values()))
    if len(areas) >= 2 and joint and not (partial and _has_separate_part_area(subject, areas)):
        return _plausible_area(sum(areas.values()))
    if partial:
        title_area = _area_m2(title or "")
        if title_area is not None and len(AREA_UNIT_RE.findall(title or "")) == 1:
            return title_area
        return None
    return _sum_title_areas(title or "") or _area_m2(title or "") or _area_m2(text or "")


def _has_separate_part_area(subject: str, parcel_areas: dict[str, float]) -> bool:
    """Osobna powierzchnia części, mniejsza od powierzchni wskazanych działek."""
    stated = []
    for match in AREA_UNIT_RE.finditer(subject or ""):
        area = _area_m2(match.group(0))
        if area is not None:
            stated.append(area)
    known = set(parcel_areas.values())
    parcel_total = sum(parcel_areas.values())
    return any(area not in known and area < parcel_total - 1 for area in stated)


def _sum_title_areas(title: str) -> float | None:
    matches = list(AREA_UNIT_RE.finditer(title or ""))
    if len(matches) < 2:
        return None
    total = 0.0
    for match in matches:
        piece = _area_m2(match.group(0))
        if piece is None:
            return None
        total += piece
    return _plausible_area(total)


def _page_matches_title(title: str, page_text: str) -> bool:
    stop = {
        "sprzedaż", "sprzedaz", "nieruchomości", "nieruchomosci", "przetarg", "wykaz",
        "ogłoszenie", "ogloszenie", "działka", "dzialka", "gmina", "obręb", "obreb",
        "ustny", "nieograniczony", "bezprzetargowym", "przeznaczeniu", "trybie",
    }
    tokens = [
        token for token in re.findall(r"[A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż0-9\-]{6,}", title or "")
        if token.lower() not in stop
    ]
    if not tokens:
        return True
    blob = (page_text or "").lower()
    return any(token.lower() in blob for token in tokens[:6])


def _relevant_attachments(page_html: str, page_url: str, title: str) -> list[str]:
    links = attachment_urls(page_html, page_url)
    parcels = extract_fields(title).get("parcel_numbers") or []
    if not parcels:
        return []
    matched = []
    for link in links:
        blob = link.lower().replace("%2f", "/")
        if any(parcel.lower() in blob or parcel.replace("/", "-") in blob or parcel.replace("/", "") in blob for parcel in parcels):
            matched.append(link)
    if matched:
        return matched[:2]
    # Detail page with a single announcement attachment and no parcel number in the file name.
    if len(links) == 1:
        return links
    return []


def _enrich_one(item: dict) -> dict:
    updated = dict(item)
    url = item.get("url") or ""
    if not url.startswith("http"):
        return updated
    cached = _cached_detail(url)
    if cached:
        return _apply_fields(updated, cached)
    notes = []
    texts = [item.get("title") or "", item.get("location_text") or ""]
    page_html = ""
    try:
        wait_for_host(url)
        response = _http_get(url)
        page_html = response.text if "html" in (response.headers.get("content-type") or "html") or response.text[:20].lstrip().startswith("<") else ""
        if page_html:
            page_html = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", page_html, flags=re.I | re.S)
            page_text = _plain(page_html)
            title_parcels = extract_fields(item.get("title") or "").get("parcel_numbers") or []
            if title_parcels and not any(parcel in page_text for parcel in title_parcels):
                notes.append("Strona ogłoszenia nie potwierdziła numeru działki z tytułu.")
                page_html = ""
            elif "eto.um.warszawa.pl/category/" in url and url.rstrip("/").rsplit("/", 1)[-1] not in page_html:
                notes.append("Strona ogłoszenia nie potwierdziła numeru ogłoszenia.")
                page_html = ""
            elif not _page_matches_title(item.get("title") or "", page_text):
                notes.append("Strona ogłoszenia nie potwierdziła tytułu pozycji.")
                page_html = ""
            else:
                texts.append(page_text)
        elif response.content:
            text, note = bytes_to_text(response.content, response.headers.get("content-type") or "", url)
            if text:
                texts.append(text)
            if note:
                notes.append(note)
    except Exception as exc:
        notes.append("Nie pobrano strony ogłoszenia.")
        log.info("Szczegóły przetargu %s: %s", url, exc)
    if page_html:
        for attach in _relevant_attachments(page_html, url, item.get("title") or ""):
            try:
                wait_for_host(attach)
                payload = _http_get(attach)
                text, note = bytes_to_text(payload.content, payload.headers.get("content-type") or "", str(payload.url))
                if text:
                    texts.append(text)
                if note:
                    notes.append(note)
            except Exception as exc:
                notes.append("Nie pobrano załącznika ogłoszenia.")
                log.info("Załącznik przetargu %s: %s", attach, exc)
    combined = " ".join(texts)
    fields = extract_fields(combined)
    title_area = _area_m2(item.get("title") or "")
    title_parcels = extract_fields(item.get("title") or "").get("parcel_numbers") or []
    collective = (
        combined.lower().count("cena wywoławcza") + combined.lower().count("cena wywolawcza") > 2
        or len(fields.get("parcel_numbers") or []) > 4
    )
    if collective:
        fields["price_total"] = extract_fields(item.get("title") or "").get("price_total")
        fields["price_note"] = None
        fields["parcel_numbers"] = title_parcels
        notes.append("Strona zbiorcza nie została użyta do odczytu ceny i powierzchni.")
        fields["area_m2"] = title_area
    else:
        if title_parcels:
            fields["parcel_numbers"] = title_parcels
        fields["area_m2"] = _sold_area_m2(item.get("title") or "", combined)
    fields["partial_sale"] = _is_partial_sale(item.get("title") or "") or _is_partial_sale(
        _announcement_subject(item.get("title") or "", combined)
    )
    if notes:
        fields["enrichment_note"] = notes[0]
    if len(texts) > 2:
        _store_detail(url, fields)
    return _apply_fields(updated, fields)


def _apply_fields(item: dict, fields: dict) -> dict:
    updated = dict(item)
    if updated.get("price_total") is None and fields.get("price_total") is not None:
        updated["price_total"] = fields["price_total"]
        updated["price_note"] = fields.get("price_note")
    if updated.get("area_m2") is None and fields.get("area_m2") is not None:
        updated["area_m2"] = _plausible_area(fields.get("area_m2"))
    if not updated.get("gmina") and fields.get("gmina"):
        updated["gmina"] = fields["gmina"]
    if not updated.get("obreb") and fields.get("obreb"):
        updated["obreb"] = fields["obreb"]
    if fields.get("parcel_numbers"):
        updated["parcel_numbers"] = fields["parcel_numbers"]
    if fields.get("kw_number") and not updated.get("kw_number"):
        updated["kw_number"] = fields["kw_number"]
    if fields.get("location_text") and not updated.get("location_text"):
        updated["location_text"] = fields["location_text"]
    if fields.get("enrichment_note"):
        updated["enrichment_note"] = fields["enrichment_note"]
    if fields.get("partial_sale"):
        updated["partial_sale"] = True
    if fields.get("area_m2") is not None and updated.get("partial_sale"):
        updated["area_m2"] = _plausible_area(fields.get("area_m2"))
    # Title often already names the parcel even when the detail page was not fetched.
    title_fields = extract_fields(updated.get("title") or "")
    if not updated.get("parcel_numbers") and title_fields.get("parcel_numbers"):
        updated["parcel_numbers"] = title_fields["parcel_numbers"]
    if not updated.get("obreb") and title_fields.get("obreb"):
        updated["obreb"] = title_fields["obreb"]
    if not updated.get("gmina") and title_fields.get("gmina"):
        updated["gmina"] = title_fields["gmina"]
    return updated


def _resolve_item_parcels(item: dict) -> dict:
    updated = _apply_fields(dict(item), {})
    title_parcels = extract_fields(updated.get("title") or "").get("parcel_numbers") or []
    if title_parcels:
        updated["parcel_numbers"] = title_parcels
    if updated.get("teryt"):
        return updated
    numbers = list(updated.get("parcel_numbers") or [])
    if not numbers:
        return updated
    resolved = []
    for number in numbers:
        teryt = _lookup_parcel_teryt(
            updated.get("gmina"),
            updated.get("obreb"),
            number,
            county=updated.get("powiat") or updated.get("county"),
            teryt_prefix=updated.get("teryt_gmina"),
        )
        if teryt:
            resolved.append({"parcel_number": number, "teryt": teryt})
    updated["parcels"] = resolved
    if len(resolved) == 1 and len(numbers) == 1:
        updated["teryt"] = resolved[0]["teryt"]
    elif len(resolved) > 1 and len(resolved) == len(numbers):
        updated["teryt"] = resolved[0]["teryt"]
        updated["enrichment_note"] = updated.get("enrichment_note") or (
            "Ogłoszenie obejmuje kilka działek. Do porównania użyto pierwszej ustalonej działki, a lista działek zostaje przy pozycji."
        )
    return updated


def _lookup_parcel_teryt(
    gmina: str | None,
    obreb: str | None,
    number: str,
    county: str | None = None,
    teryt_prefix: str | None = None,
) -> str | None:
    if _teryt_lookup_impl is not None:
        return _teryt_lookup_impl(gmina, obreb, number)
    if os.environ.get("TENDERS_ENRICH", "1") == "0":
        return None
    if not obreb or not number:
        return None
    global _uldk_unreachable
    if _uldk_unreachable:
        return None
    query = f"{obreb} {number}"
    try:
        from app.services import client, resolve_named_parcel
        with client() as http:
            found = resolve_named_parcel(
                http,
                obreb=obreb,
                number=number,
                gmina=gmina,
                county=county,
                teryt_prefix=teryt_prefix,
            )
    except Exception as exc:
        text = str(exc).lower()
        if "ssl" in text or "connect" in text or "timed out" in text:
            _uldk_unreachable = True
        log.info("Nie ustalono TERYT dla %s: %s", query, exc)
        return None
    if found and found.get("teryt"):
        return found["teryt"]
    return None


def _cached_detail(url: str) -> dict | None:
    cached = _detail_memory.get(url)
    if cached and cached.get("parser_version") == 3:
        return cached
    try:
        from app.db import get_tender_detail_cache
        row = get_tender_detail_cache(url)
    except Exception:
        return None
    if not row:
        return None
    extracted = row.get("extracted") or {}
    if extracted.get("parser_version") != 3:
        return None
    _detail_memory[url] = extracted
    return extracted


def _store_detail(url: str, fields: dict) -> None:
    stored = {key: fields.get(key) for key in (
        "price_total", "price_note", "area_m2", "parcel_numbers", "obreb", "gmina",
        "kw_number", "location_text", "enrichment_note", "partial_sale",
    )}
    stored["parser_version"] = 3
    _detail_memory[url] = stored
    try:
        from app.db import save_tender_detail_cache
        save_tender_detail_cache(url, content_hash(json_bytes(stored)), stored)
    except Exception as exc:
        log.info("Nie zapisano pamięci szczegółów przetargu: %s", exc)


def json_bytes(value: dict) -> bytes:
    import json
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _with_opportunity(item: dict) -> dict:
    from app.valuation import OPPORTUNITY_DISCOUNT_PCT, compare_asking_price

    enriched = dict(item)
    price = item.get("price_total")
    area = item.get("area_m2")
    price_per_m2 = None
    if price is not None and area:
        try:
            if float(price) > 0 and float(area) > 0:
                price_per_m2 = round(float(price) / float(area), 2)
        except (TypeError, ValueError):
            price_per_m2 = None
    enriched.update(_empty_opportunity(price_per_m2))
    if price is None or area is None or price_per_m2 is None:
        return enriched
    if price_per_m2 > 20000 or price_per_m2 < 0.5:
        enriched["price_per_m2"] = None
        enriched["rcn_note"] = "Cena lub powierzchnia wymaga sprawdzenia w ogłoszeniu"
        return enriched
    lookup = _cached_rcn_lookup(item)
    if not lookup or not lookup.get("ready") or lookup.get("median_per_m2") is None:
        return enriched
    transactions = lookup.get("transactions")
    if transactions is None or int(transactions) < 3:
        return enriched
    comparison = compare_asking_price(
        float(price),
        area_m2=float(area),
        median_per_m2=float(lookup["median_per_m2"]),
        valuation_ready=True,
        threshold_pct=OPPORTUNITY_DISCOUNT_PCT,
    )
    if not comparison.get("comparable"):
        return enriched
    discount = comparison.get("discount_pct")
    partial = bool(item.get("partial_sale")) or _is_partial_sale(item.get("title") or "")
    if discount is not None and (discount < -95 or (partial and discount > 90)):
        enriched["price_per_m2"] = price_per_m2
        enriched["rcn_note"] = "Cena lub powierzchnia wymaga sprawdzenia w ogłoszeniu"
        return enriched
    enriched.update(
        {
            "price_per_m2": comparison.get("asking_per_m2") or price_per_m2,
            "rcn_median_per_m2": comparison.get("rcn_median_per_m2"),
            "rcn_transactions": int(transactions),
            "discount_pct": comparison.get("discount_pct"),
            "is_opportunity": None,
            "rcn_basis_label": lookup.get("label"),
            "rcn_note": lookup.get("label"),
        }
    )
    return enriched


def _rcn_cache_key(item: dict) -> str | None:
    teryt = (item.get("teryt") or "").strip()
    if teryt:
        return f"teryt:{teryt}"
    gmina = (item.get("gmina") or "").strip()
    obreb = _obreb_name(item)
    if gmina or obreb:
        return f"place:{(gmina or '').lower()}|{(obreb or '').lower()}"
    return None


def _obreb_name(item: dict) -> str | None:
    match = OBREB_RE.search(item.get("title") or "")
    if not match:
        return None
    name = re.sub(r"\s+", " ", match.group(1)).strip(" .")
    return name or None


def _cached_rcn_lookup(item: dict) -> dict | None:
    key = _rcn_cache_key(item)
    if not key:
        return None
    with _rcn_lock:
        if key in _rcn_cache:
            return _rcn_cache[key]
    try:
        if _rcn_lookup_impl is not None:
            found = _rcn_lookup_impl(item)
        elif os.environ.get("TENDERS_RCN", "1") == "0":
            found = None
        else:
            found = _live_rcn_lookup(item)
    except Exception as exc:
        log.info("Nie policzono mediany RCN dla przetargu: %s", exc)
        found = None
    with _rcn_lock:
        _rcn_cache[key] = found
    return found


def _live_rcn_lookup(item: dict) -> dict | None:
    teryt = (item.get("teryt") or "").strip()
    if teryt:
        saved = _saved_parcel_median(teryt)
        if saved:
            return saved
        return _live_parcel_median(teryt, item.get("area_m2"))
    return _saved_place_median(item)


def _saved_parcel_median(teryt: str) -> dict | None:
    try:
        from app.db import get_parcel
        report = get_parcel(teryt)
    except Exception:
        return None
    if not report:
        return None
    zoning = report.get("zoning") or {}
    zone_rcn = report.get("zone_rcn") or {}
    building_m2 = zoning.get("building_m2") or 0
    farm_m2 = zoning.get("agricultural_m2") or 0
    if building_m2 and building_m2 >= farm_m2:
        zone = zone_rcn.get("building") or {}
        if zone.get("ready") and zone.get("median_per_m2") and (zone.get("n") or 0) >= 3:
            return {
                "ready": True,
                "median_per_m2": zone["median_per_m2"],
                "transactions": zone.get("n"),
                "label": (
                    f"mediana RCN strefy budowlanej działki {teryt} "
                    f"({zone.get('n')} transakcji)"
                ),
            }
    if farm_m2 and farm_m2 > building_m2:
        zone = zone_rcn.get("agricultural") or {}
        if zone.get("ready") and zone.get("median_per_m2") and (zone.get("n") or 0) >= 3:
            return {
                "ready": True,
                "median_per_m2": zone["median_per_m2"],
                "transactions": zone.get("n"),
                "label": (
                    f"mediana RCN strefy rolnej działki {teryt} "
                    f"({zone.get('n')} transakcji)"
                ),
            }
    valuation = report.get("valuation") or {}
    if valuation.get("ready") and valuation.get("median_per_m2") and (valuation.get("n") or 0) >= 3:
        return {
            "ready": True,
            "median_per_m2": valuation["median_per_m2"],
            "transactions": valuation.get("n"),
            "label": (
                f"mediana RCN działek niezabudowanych wokół działki {teryt} "
                f"({valuation.get('n')} transakcji)"
            ),
        }
    return None


def _live_parcel_median(teryt: str, area_m2: float | None) -> dict | None:
    from datetime import date

    from shapely import wkt

    from app.config import RCN_MONTHS, RCN_RADIUS_M
    from app.geometry import as_multipolygon
    from app.services import fetch_parcel, fetch_rcn
    from app.valuation import build_valuation

    with httpx.Client(timeout=45.0, headers={"User-Agent": TENDER_USER_AGENT}) as http:
        found = fetch_parcel(http, query=teryt, lon=None, lat=None)
        parcel = found.get("parcel") or {}
        raw_wkt = parcel.get("geom_wkt")
        if not raw_wkt:
            return None
        geom = as_multipolygon(wkt.loads(raw_wkt))
        deals, error = fetch_rcn(http, geom)
    if error and not deals:
        return None
    valuation = build_valuation(
        deals or [],
        area_m2=None if area_m2 is None else float(area_m2),
        area_source="ogłoszenie",
        today=date.today(),
        months=RCN_MONTHS,
        radius_m=RCN_RADIUS_M,
    )
    if not valuation.get("ready") or (valuation.get("n") or 0) < 3:
        return None
    return {
        "ready": True,
        "median_per_m2": valuation.get("median_per_m2"),
        "transactions": valuation.get("n"),
        "label": (
            f"mediana RCN działek niezabudowanych wokół działki {teryt} "
            f"({valuation.get('n')} transakcji)"
        ),
    }


def _saved_place_median(item: dict) -> dict | None:
    from app.valuation import quantile

    gmina = (item.get("gmina") or "").strip() or None
    obreb = _obreb_name(item)
    if not gmina and not obreb:
        return None
    try:
        from app.db import parcels_with_rcn_for_location
        rows = parcels_with_rcn_for_location(gmina=gmina, location_text=None if gmina else obreb)
    except Exception:
        return None
    scope = "gminie"
    place = gmina
    if obreb:
        needle = obreb.lower()
        narrowed = [
            row for row in rows
            if needle in str(row.get("precinct") or "").lower()
        ]
        if len(narrowed) >= 3:
            rows = narrowed
            scope = "obrębie"
            place = obreb
        elif not gmina:
            return None
    medians = [float(row["rcn_median_per_m2"]) for row in rows if row.get("rcn_median_per_m2") is not None]
    if len(medians) < 3 or not place:
        return None
    median = quantile(medians, 0.5)
    if median is None or median <= 0:
        return None
    return {
        "ready": True,
        "median_per_m2": median,
        "transactions": len(medians),
        "label": (
            f"mediana RCN z zapisanych prześwietleń w {scope} {place} "
            f"({len(medians)} działek)"
        ),
    }


def _tender_stats(items: list[dict]) -> dict:
    return {
        "in_area": sum(1 for item in items if item.get("in_target_area")),
        "with_price": sum(1 for item in items if item.get("price_total") is not None),
        "with_area": sum(1 for item in items if item.get("area_m2") is not None),
        "with_both": sum(
            1 for item in items if item.get("price_total") is not None and item.get("area_m2") is not None
        ),
        "with_teryt": sum(1 for item in items if item.get("teryt")),
        "comparable": sum(1 for item in items if item.get("discount_pct") is not None),
        "opportunities": sum(1 for item in items if item.get("is_opportunity") is True),
    }


def _effective_threshold(min_discount: float | None) -> float:
    from app.valuation import OPPORTUNITY_DISCOUNT_PCT

    if min_discount is None:
        return float(OPPORTUNITY_DISCOUNT_PCT)
    try:
        value = float(min_discount)
    except (TypeError, ValueError):
        return float(OPPORTUNITY_DISCOUNT_PCT)
    if value < 0:
        return 0.0
    if value > 100:
        return 100.0
    return value


def _with_threshold(item: dict, threshold: float) -> dict:
    from app.valuation import meets_discount_threshold

    updated = dict(item)
    discount = updated.get("discount_pct")
    if discount is None:
        updated["is_opportunity"] = None
    else:
        updated["is_opportunity"] = meets_discount_threshold(discount, threshold)
    updated["opportunity_threshold_pct"] = threshold
    return updated


def _scoped_snapshot(
    snapshot: dict,
    scope: str | None,
    only_opportunities: bool = False,
    min_discount: float | None = None,
) -> dict:
    wanted = "all" if (scope or "").strip().lower() == "all" else "target"
    threshold = _effective_threshold(min_discount)
    items = [_with_threshold(item, threshold) for item in (snapshot.get("items") or [])]
    outside = sum(1 for item in items if not item.get("in_target_area"))
    if wanted != "all":
        items = [item for item in items if item.get("in_target_area")]
    if only_opportunities:
        items = [item for item in items if item.get("is_opportunity") is True]
    scoped = dict(snapshot)
    scoped["items"] = items
    scoped["scope"] = wanted
    scoped["only_opportunities"] = bool(only_opportunities)
    scoped["min_discount"] = threshold
    scoped["items_outside"] = outside
    scoped["stats"] = _tender_stats(items)
    if wanted != "all":
        scoped["message"] = (
            (snapshot.get("message") or "")
            + " Domyślnie lista pokazuje województwo mazowieckie."
        ).strip()
    return scoped


def _date_phrase(text: str) -> str | None:
    blob = text or ""
    match = re.search(r"\b(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}:\d{2}))?", blob)
    if match:
        stamp = f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
        if match.group(4):
            return f"{stamp} {match.group(4)}"
        return stamp
    match = re.search(r"(?<![\d.])(\d{1,2})[./](\d{1,2})[./](\d{4})\b", blob)
    if match:
        day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
        try:
            return datetime(year, month, day).date().isoformat()
        except ValueError:
            return None
    match = re.search(
        r"\b(\d{1,2})\s+(stycznia|lutego|marca|kwietnia|maja|czerwca|lipca|sierpnia|września|wrzesnia|października|pazdziernika|listopada|grudnia|styczeń|luty|marzec|kwiecień|maj|czerwiec|lipiec|sierpień|wrzesień|październik|listopad|grudzień)\s+(\d{4})",
        blob,
        re.I,
    )
    if match:
        day = int(match.group(1))
        month = MONTHS[match.group(2).lower()]
        year = int(match.group(3))
        try:
            return datetime(year, month, day).date().isoformat()
        except ValueError:
            return None
    return None


def _anchors(page_html: str):
    return ANCHOR_RE.findall(page_html or "")


def _plain(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value or "")
    text = html.unescape(text).replace("\u200b", "")
    return re.sub(r"\s+", " ", text).strip()


def _xml_text(block: str, tag: str) -> str:
    match = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", block or "", re.I | re.S)
    if not match:
        return ""
    raw = match.group(1)
    cdata = re.search(r"<!\[CDATA\[(.*?)\]\]>", raw, re.S)
    if cdata:
        raw = cdata.group(1)
    return _plain(raw)


def _xml_attr(block: str, tag: str, attr: str) -> str:
    match = re.search(rf"<{tag}\b[^>]*{attr}=\"([^\"]+)\"", block or "", re.I)
    return match.group(1) if match else ""


def _dedupe(items: list[dict]) -> list[dict]:
    seen_url = set()
    seen_title = set()
    out = []
    for item in items:
        url = (item.get("url") or "").split("#")[0].rstrip("/")
        title = re.sub(r"\s+", " ", (item.get("title") or "").lower()).strip()
        title_key = (title, item.get("deadline") or "")
        url_key = (url, title)
        if url and url_key in seen_url:
            continue
        if title and title_key in seen_title:
            continue
        if url:
            seen_url.add(url_key)
        if title:
            seen_title.add(title_key)
        out.append(item)
    return out


def _cached_snapshot() -> dict | None:
    with _lock:
        return _snapshot


def _is_stale(snapshot: dict) -> bool:
    stamp = snapshot.get("refreshed_at")
    if not stamp:
        return True
    try:
        parsed = datetime.fromisoformat(stamp)
    except ValueError:
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - parsed > _CACHE_TTL


def _refresh_in_background() -> None:
    """Odświeżanie zostaje w wątku tła. Żądanie WWW nie uruchamia pełnego skanu."""
    return


def _background_loop() -> None:
    time.sleep(max(0.0, _START_DELAY_S))
    while True:
        try:
            _refresh_next_batch()
        except Exception as exc:
            log.warning("Partia odświeżenia przetargów nie doszła do skutku: %s", exc)
        time.sleep(max(1.0, _BATCH_PAUSE_S))


def _refresh_next_batch() -> None:
    global _cycle_index, _snapshot, _refreshing
    providers = list(PROVIDERS)
    if not providers:
        return
    with _lock:
        if _refreshing:
            return
        _refreshing = True
        start = _cycle_index
    try:
        batch = providers[start: start + max(1, _BATCH_SIZE)]
        if not batch:
            batch = providers[: max(1, _BATCH_SIZE)]
            start = 0
        pool = _worker_pool()
        futures = {pool.submit(_safe_fetch, provider): provider for provider in batch}
        try:
            for future in as_completed(futures, timeout=max(15.0, _FETCH_TIMEOUT * 3)):
                provider = futures[future]
                try:
                    _cycle_results[provider.id] = future.result()
                except Exception as exc:
                    _cycle_results[provider.id] = {
                        "status": "error",
                        "items": [],
                        "error": str(exc),
                        "checked_at": _now_iso(),
                    }
        except TimeoutError:
            for future, provider in futures.items():
                if provider.id not in _cycle_results:
                    _cycle_results[provider.id] = {
                        "status": "error",
                        "items": [],
                        "error": "Przekroczono czas oczekiwania na źródło.",
                        "checked_at": _now_iso(),
                    }
        next_index = start + len(batch)
        finished = next_index >= len(providers)
        snapshot = _snapshot_from_results(providers, dict(_cycle_results), finished=finished)
        with _lock:
            _snapshot = snapshot
            _cycle_index = 0 if finished else next_index
            if finished:
                _cycle_results.clear()
        if finished:
            try:
                from app.tender_notify import notify_tender_opportunities

                notify_tender_opportunities(snapshot.get("items") or [])
            except Exception as exc:
                log.warning("Alerty okazji z przetargów nie wyszły: %s", exc)
    finally:
        with _lock:
            _refreshing = False


def _snapshot_from_results(providers: list[TenderProvider], results: dict[str, dict], *, finished: bool) -> dict:
    previous = _cached_snapshot() or {}
    items: list[dict] = []
    errors: list[dict] = []
    sources_status = []
    source_by_id = {item["id"]: item for item in SOURCES}
    for provider in providers:
        row = results.get(provider.id)
        if row is None:
            continue
        source = source_by_id.get(getattr(provider, "id", ""), {})
        sources_status.append(
            {
                "id": provider.id,
                "name": provider.name,
                "url": getattr(provider, "url", None) or source.get("url") or "",
                "status": row["status"],
                "items_count": len(row["items"]),
                "checked_at": row["checked_at"],
                "error": row.get("error"),
            }
        )
        if row["status"] in {"error", "blocked"}:
            errors.append({"id": provider.id, "name": provider.name, "error": row.get("error") or row["status"]})
        items.extend(row["items"])
    if not finished and previous.get("items"):
        seen = {(item.get("url"), item.get("title")) for item in items}
        for item in previous.get("items") or []:
            key = (item.get("url"), item.get("title"))
            if key not in seen:
                items.append(item)
    items = _dedupe(items)
    items = [item for item in items if _still_current(item)]
    if finished:
        items = _enrich_items(items)
        items = [_with_opportunity(item) for item in items]
    items.sort(key=lambda item: (item.get("deadline") is None, item.get("deadline") or "9999", item.get("title") or ""))
    ok_count = sum(1 for row in sources_status if row["status"] in {"ok", "empty"})
    return {
        "status": "ok" if items else "empty",
        "message": (
            "Lista jest odświeżana partiami z publicznych źródeł. "
            "Cena, powierzchnia, termin i TERYT są tylko wtedy, gdy były w ogłoszeniu."
        ),
        "links": PUBLIC_LINKS,
        "items": items,
        "errors": errors,
        "sources": sources_status,
        "sources_ok": ok_count,
        "sources_total": len(providers),
        "refreshed_at": _now_iso() if finished else previous.get("refreshed_at"),
        "refresh_seconds": 0,
        "coverage": coverage_payload(),
        "partial": not finished,
    }


def _normalize_day(value: str) -> str:
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value or ""):
        return value
    parsed = _date_phrase(value or "")
    return parsed or value


def _still_current(item: dict) -> bool:
    deadline = item.get("deadline") or ""
    day = deadline[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return True
    try:
        parsed = datetime.fromisoformat(day).date()
    except ValueError:
        return True
    return parsed >= datetime.now(timezone.utc).date()


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _get_text(url: str) -> str:
    response = _http_get(url)
    response.encoding = response.encoding or "utf-8"
    return response.text


def _get_bytes(url: str) -> bytes:
    return _http_get(url).content


def _http_get(url: str) -> httpx.Response:
    if _http_get_impl is not None:
        return _http_get_impl(url)
    _respect_robots(url)
    headers = {
        "User-Agent": TENDER_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/rss+xml,application/json,application/pdf,*/*",
    }
    host_lock = _lock_for_url(url)
    try:
        with host_lock:
            with _client().stream("GET", url, headers=headers) as response:
                chunks: list[bytes] = []
                size = 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > _MAX_BYTES:
                        raise RuntimeError(f"{url} przekroczyło limit {_MAX_BYTES} bajtów.")
                    chunks.append(chunk)
                content = b"".join(chunks)
                status_code = response.status_code
                resp_headers = response.headers
                request = response.request
    except httpx.TimeoutException as exc:
        raise RuntimeError(f"{url} nie odpowiedziało w czasie {_FETCH_TIMEOUT:.0f} s.") from exc
    except httpx.HTTPError as exc:
        raise RuntimeError(f"{url} nie odpowiedziało: {exc}") from exc
    built = httpx.Response(status_code, headers=resp_headers, content=content, request=request)
    if built.status_code in {401, 403, 429}:
        raise RuntimeError(f"{url} zablokowało automatyczne pobranie (HTTP {built.status_code}).")
    if built.status_code != 200:
        raise RuntimeError(f"{url} zwróciło HTTP {built.status_code}.")
    if not built.content:
        raise RuntimeError(f"{url} zablokowało automatyczne pobranie.")
    head = built.content[:500]
    if b"Incapsula" in head or b"_Incapsula_Resource" in head:
        raise RuntimeError(f"{url} zablokowało automatyczne pobranie.")
    return built


def _respect_robots(url: str) -> None:
    parsed = urlparse(url)
    host = f"{parsed.scheme}://{parsed.netloc}"
    parser = _robots.get(host)
    if host not in _robots:
        parser = RobotFileParser()
        robots_url = host + "/robots.txt"
        try:
            response = _client().get(robots_url, timeout=4)
            if response.status_code == 200 and response.text:
                parser.parse(response.text.splitlines())
            else:
                parser = None
        except Exception:
            parser = None
        _robots[host] = parser
        parser = _robots[host]
    if parser is None:
        return
    if not parser.can_fetch(TENDER_USER_AGENT, url):
        raise RuntimeError(f"{url} jest wyłączone w robots.txt.")


def _worker_pool() -> ThreadPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=max(1, min(_WORKERS, 6)), thread_name_prefix="tenders")
    return _pool


def _client() -> httpx.Client:
    global _http_client
    if _http_client is None:
        _http_client = httpx.Client(
            timeout=_FETCH_TIMEOUT,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=6, max_keepalive_connections=4),
            headers={"User-Agent": TENDER_USER_AGENT},
        )
    return _http_client


def _lock_for_url(url: str) -> threading.Lock:
    host = urlparse(url).netloc.lower()
    with _host_locks_guard:
        lock = _host_locks.get(host)
        if lock is None:
            lock = threading.Lock()
            _host_locks[host] = lock
        return lock


def _backoff_reason(source_id: str) -> str | None:
    row = _backoff.get(source_id)
    if not row:
        return None
    until, reason = row
    if time.monotonic() >= until:
        _backoff.pop(source_id, None)
        return None
    return reason


def _remember_backoff(source_id: str, reason: str) -> None:
    _backoff[source_id] = (time.monotonic() + _BACKOFF_S, reason)


def _clear_backoff(source_id: str) -> None:
    _backoff.pop(source_id, None)
