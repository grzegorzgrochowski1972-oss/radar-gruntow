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

from app.tender_sources import SOURCES, public_links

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
AREA_M2_RE = re.compile(
    r"(\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d+)?)\s*m(?:2|²)",
    re.IGNORECASE,
)
AREA_HA_RE = re.compile(r"(\d+[.,]\d+)\s*ha\b", re.IGNORECASE)
MONTHS = {
    "stycznia": 1, "lutego": 2, "marca": 3, "kwietnia": 4, "maja": 5, "czerwca": 6,
    "lipca": 7, "sierpnia": 8, "września": 9, "wrzesnia": 9, "października": 10,
    "pazdziernika": 10, "listopada": 11, "grudnia": 12,
    "styczeń": 1, "luty": 2, "marzec": 3, "kwiecień": 4, "maj": 5, "czerwiec": 6,
    "lipiec": 7, "sierpień": 8, "wrzesień": 9, "październik": 10, "listopad": 11, "grudzień": 12,
}
TARGET_POWIATY = {
    "piaseczyński", "grójecki", "pruszkowski", "warszawski zachodni", "grodziski",
    "otwocki", "warszawski", "legionowski", "wołomiński", "miński", "nowodworski",
}
TARGET_GMINY = {
    "piaseczno", "konstancin-jeziorna", "góra kalwaria", "gora kalwaria", "lesznowola",
    "prażmów", "prazmow", "tarczyn", "grójec", "grojec", "belsk duży", "błędów",
    "chynów", "goszczyn", "jasieniec", "mogielnica", "nowe miasto nad pilicą", "pniewy",
    "warka", "pruszków", "piastów", "brwinów", "michałowice", "nadarzyn", "raszyn",
    "ożarów mazowiecki", "żomianki", "łomianki", "stare babice", "izabelin", "leszno",
    "błonie", "kampinos", "grodzisk mazowiecki", "milanówek", "podkowa leśna", "jaktorów",
    "żabia wola", "baranów", "otwock", "józefów", "karczew", "celestynów", "wiązowna",
    "kołbiel", "osieck", "sobienie-jeziory", "warszawa", "legionowo", "wołomin",
    "mińsk mazowiecki", "nowy dwór mazowiecki", "piekut",
}

_CACHE_TTL = timedelta(hours=3)
_FETCH_TIMEOUT = 9.0
_OVERALL_BUDGET = 28.0
_WORKERS = 10
_lock = threading.Lock()
_snapshot: dict | None = None
_refreshing = False
_robots: dict[str, RobotFileParser | None] = {}
_http_get_impl = None  # test hook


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
    for source in SOURCES:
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


def tender_status() -> dict:
    snapshot = _cached_snapshot()
    if snapshot is None:
        snapshot = refresh_tenders(wait=True)
    elif _is_stale(snapshot):
        _refresh_in_background()
    return snapshot


def start_tender_refresh() -> None:
    if os.environ.get("TENDERS_BACKGROUND", "1") == "0":
        return
    thread = threading.Thread(target=_background_loop, name="tenders-refresh", daemon=True)
    thread.start()


def refresh_tenders(*, wait: bool = True) -> dict:
    global _refreshing, _snapshot
    with _lock:
        if _refreshing and _snapshot is not None:
            return _snapshot
        _refreshing = True
    try:
        snapshot = _collect()
        with _lock:
            _snapshot = snapshot
        return snapshot
    finally:
        with _lock:
            _refreshing = False


def reset_tender_cache() -> None:
    global _snapshot
    with _lock:
        _snapshot = None
    _robots.clear()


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
    if source.get("id", "").startswith("wojewoda"):
        items = [item for item in items if _mentions_target_area(item.get("title") or "")]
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
    cleaned = re.sub(r"<img\b[^>]*>", " ", page_html or "", flags=re.I)
    items = []
    cards = re.findall(
        r'<a href="(/licytacje/\d+/[^"]+)" class="auction" id="AT_AuctionCard_Card-\d+".*?(?=<a href="/licytacje/\d+/|$)',
        cleaned,
        re.S,
    )
    parts = re.split(r'(<a href="/licytacje/\d+/[^"]+" class="auction" id="AT_AuctionCard_Card-\d+")', cleaned)
    parsed_cards = []
    for index in range(1, len(parts), 2):
        header = parts[index]
        body = parts[index + 1] if index + 1 < len(parts) else ""
        href_match = re.search(r'href="(/licytacje/\d+/[^"]+)"', header)
        parsed_cards.append((href_match.group(1) if href_match else None, header + body))
    if not parsed_cards:
        parsed_cards = [(href, "") for href in cards]
    for href, part in parsed_cards:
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
        if not _komornik_in_target_area(text):
            continue
        url = urljoin("https://licytacje.komornik.pl/", href)
        title = _komornik_title(text) or href.rsplit("/", 1)[-1].replace("-", " ")
        item = _item_from_text(title, url, source["name"], source, extra=text)
        item["kind"] = "licytacja komornicza"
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
    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        futures = {pool.submit(_safe_fetch, provider): provider for provider in providers}
        try:
            for future in as_completed(futures, timeout=timeout):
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
            "Dodaj wpis w app/tender_sources.py. Parser zwraca tylko pola odczytane z ogłoszenia: "
            "url, title, price_total, area_m2, teryt, deadline, source_name."
        ),
    }


def _safe_fetch(provider: TenderProvider) -> dict:
    checked = _now_iso()
    try:
        items = provider.fetch() or []
        cleaned = []
        source = next((item for item in SOURCES if item["id"] == provider.id or item["name"] == provider.name), None)
        for item in items:
            if not item.get("url") or not item.get("title"):
                continue
            cleaned.append(_decorate(item, source or {"name": provider.name}, default_kind=item.get("kind")))
        status = "ok" if cleaned else "empty"
        return {"status": status, "items": cleaned, "error": None, "checked_at": checked}
    except Exception as exc:
        text = str(exc)
        blocked = any(word in text.lower() for word in ("zablok", "403", "incapsula", "javascript", "cloudflare", "robots.txt"))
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
    return {
        "title": title,
        "url": item.get("url"),
        "source_name": item.get("source_name") or source.get("name"),
        "price_total": item.get("price_total"),
        "area_m2": item.get("area_m2"),
        "teryt": item.get("teryt"),
        "deadline": item.get("deadline"),
        "county": county,
        "powiat": county,
        "gmina": gmina,
        "kind": kind,
        "teryt_gmina": item.get("teryt_gmina") or source.get("teryt_gmina"),
    }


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
    if any(name in lowered for name in TARGET_GMINY) or any(name in lowered for name in TARGET_POWIATY):
        return True
    stems = (
        "piasecz", "konstancin", "kalwar", "lesznowol", "prażm", "prazm", "tarczyn",
        "grój", "groj", "belsk", "błęd", "bled", "chyn", "goszcz", "jasieniec",
        "mogielnic", "pilic", "pniew", "wark", "pruszk", "piast", "brwin",
        "michałow", "michalow", "nadarz", "raszyn", "ożar", "ozar", "łomian", "lomian",
        "babic", "izabel", "błon", "blon", "kampinos", "grodzisk", "milan",
        "podkow", "jaktor", "żabi", "zabi", "baran", "otwock", "józef", "jozef",
        "karczew", "celestyn", "wiązow", "wiazow", "kołbiel", "kolbiel", "osieck",
        "sobien", "warszaw", "legionow", "wołomin", "wolomin", "mińsk", "minsk",
        "nowy dwór", "nowy dwor", "sulejów", "sulejow",
    )
    return any(stem in lowered for stem in stems)


def _komornik_in_target_area(text: str) -> bool:
    lowered = (text or "").lower()
    if _mentions_target_area(lowered):
        return True
    other = re.search(r"pow\.\s*([a-ząćęłńóśźż\-]+)", lowered)
    if other and other.group(1) not in TARGET_POWIATY:
        return False
    return "mazowieckie" in lowered and "warszawa" in lowered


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
    blob = text or ""
    dotted = re.search(r"(\d{1,3}(?:\.\d{3})+)(?:,\d{2})?\s*(?:zł|pln)", blob, re.I)
    if dotted:
        raw = dotted.group(1).replace(".", "")
        try:
            value = float(raw)
        except ValueError:
            value = None
        if value and value > 0:
            return round(value, 2)
    match = PRICE_PLAIN_RE.search(blob) or PRICE_RE.search(blob)
    if not match:
        if dotted:
            raw = dotted.group(1).replace(".", "")
            try:
                value = float(raw)
            except ValueError:
                return None
            return round(value, 2) if value > 0 else None
        loose = re.search(r"(\d{1,3}(?:[ \u00a0]\d{3})+,\d{2})", blob)
        if not loose:
            return None
        raw = loose.group(1)
    else:
        raw = match.group(1)
    raw = raw.replace("\u00a0", " ").replace(" ", "").replace(",", ".")
    try:
        value = float(raw)
    except ValueError:
        return None
    if value <= 0:
        return None
    return round(value, 2)


def _area_before_price(text: str) -> float | None:
    match = AREA_PRICE_RE.search(text or "")
    if not match:
        return None
    hectares = float(match.group(1).replace(",", "."))
    if hectares <= 0 or hectares > 10000:
        return None
    return round(hectares * 10000, 1)


def _area_m2(text: str) -> float | None:
    match = AREA_M2_RE.search(text or "")
    if match:
        raw = match.group(1).replace("\u00a0", " ").replace(" ", "").replace(",", ".")
        try:
            value = float(raw)
        except ValueError:
            value = None
        if value and 0 < value < 10_000_000:
            return round(value, 1)
    match = AREA_HA_RE.search(text or "")
    if match:
        hectares = float(match.group(1).replace(",", "."))
        if 0 < hectares <= 10000:
            return round(hectares * 10000, 1)
    return None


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
    if os.environ.get("TENDERS_BACKGROUND", "1") == "0":
        refresh_tenders(wait=True)
        return
    thread = threading.Thread(target=refresh_tenders, kwargs={"wait": True}, daemon=True)
    thread.start()


def _background_loop() -> None:
    try:
        refresh_tenders(wait=True)
    except Exception as exc:
        log.warning("Pierwsze odświeżenie przetargów nie doszło do skutku: %s", exc)
    while True:
        time.sleep(int(_CACHE_TTL.total_seconds()))
        try:
            refresh_tenders(wait=True)
        except Exception as exc:
            log.warning("Odświeżenie przetargów nie doszło do skutku: %s", exc)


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
    try:
        with httpx.Client(timeout=_FETCH_TIMEOUT, follow_redirects=True, headers=headers) as client:
            response = client.get(url)
    except httpx.TimeoutException as exc:
        raise RuntimeError(f"{url} nie odpowiedziało w czasie {_FETCH_TIMEOUT:.0f} s.") from exc
    except httpx.HTTPError as exc:
        raise RuntimeError(f"{url} nie odpowiedziało: {exc}") from exc
    if response.status_code in {401, 403, 429}:
        raise RuntimeError(f"{url} zablokowało automatyczne pobranie (HTTP {response.status_code}).")
    if response.status_code != 200:
        raise RuntimeError(f"{url} zwróciło HTTP {response.status_code}.")
    if not response.content:
        raise RuntimeError(f"{url} zablokowało automatyczne pobranie.")
    head = response.content[:500]
    if b"Incapsula" in head or b"_Incapsula_Resource" in head:
        raise RuntimeError(f"{url} zablokowało automatyczne pobranie.")
    return response


def _respect_robots(url: str) -> None:
    parsed = urlparse(url)
    host = f"{parsed.scheme}://{parsed.netloc}"
    parser = _robots.get(host)
    if host not in _robots:
        parser = RobotFileParser()
        robots_url = host + "/robots.txt"
        try:
            with httpx.Client(timeout=4, follow_redirects=True, headers={"User-Agent": TENDER_USER_AGENT}) as client:
                response = client.get(robots_url)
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
