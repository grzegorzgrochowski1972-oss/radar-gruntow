"""Pobieranie i parsowanie ogłoszeń działek z włączonych źródeł.

Skaner respektuje robots.txt, podpisuje się User-Agentem, trzyma odstęp między
zapytaniami i cache odpowiedzi. Z ogłoszenia zostają link oraz pola kluczowe.
Zdjęcia i pełne opisy nie są zapisywane. Wyłączone źródła nie są odpytywane.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

from app.listings import extract_area_m2, extract_location, extract_price_pln, extract_teryt, html_to_text
from app.market_sources import MARKET_USER_AGENT, enabled_sources

log = logging.getLogger(__name__)

FETCH_TIMEOUT = 12.0
MAX_BYTES = 2_500_000
HOST_GAP_SECONDS = 2.0
CACHE_TTL = timedelta(hours=3)
LAND_KIND_RE = re.compile(r"dzia[łl]k|grunt|teren", re.I)
SKIP_KIND_RE = re.compile(r"lokal|mieszkan|dom |budynek|gara[zż]|kamienic", re.I)
VOIVODESHIPS = {
    "dolnośląskie", "kujawsko-pomorskie", "lubelskie", "lubuskie", "łódzkie",
    "małopolskie", "mazowieckie", "opolskie", "podkarpackie", "podlaskie",
    "pomorskie", "śląskie", "świętokrzyskie", "warmińsko-mazurskie",
    "wielkopolskie", "zachodniopomorskie",
}
GMINA_IN_TEXT_RE = re.compile(
    r"(?:gmina|gm\.)\s+([A-ZĄĆĘŁŃÓŚŹŻ][\wĄĆĘŁŃÓŚŹŻąćęłńóśźż\-]*(?:\s+[A-ZĄĆĘŁŃÓŚŹŻ][\wĄĆĘŁŃÓŚŹŻąćęłńóśźż\-]*){0,3})",
)

_robots: dict[str, RobotFileParser | None] = {}
_host_last: dict[str, float] = {}
_host_lock = threading.Lock()
_http_get_impl = None  # test hook
_memory_cache: dict[str, dict] = {}


def reset_scan_state() -> None:
    _robots.clear()
    _host_last.clear()
    _memory_cache.clear()


def fetch_enabled_listings(*, sources: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    """Zwraca (ogłoszenia, raport źródeł). Jedno źródło nie zatrzymuje pozostałych."""
    items: list[dict] = []
    report: list[dict] = []
    for source in sources if sources is not None else enabled_sources():
        if not source.get("enabled"):
            report.append({"id": source["id"], "ok": False, "skipped": True, "count": 0, "error": "wyłączone"})
            continue
        try:
            found = fetch_source(source)
            items.extend(found)
            report.append({"id": source["id"], "ok": True, "skipped": False, "count": len(found), "error": None})
        except Exception as exc:
            log.info("Źródło rynku %s niedostępne: %s", source.get("id"), exc)
            report.append({"id": source["id"], "ok": False, "skipped": False, "count": 0, "error": str(exc)})
    return items, report


def fetch_source(source: dict) -> list[dict]:
    platform = source.get("platform") or "html"
    payload = cached_get(source["url"])
    if platform == "open_json":
        return parse_open_json(payload, source=source)
    if platform == "rss":
        return parse_rss_feed(payload, source=source)
    if platform == "html":
        return parse_html_cards(payload, source=source, page_url=source["url"])
    raise RuntimeError(f"Nieznana platforma źródła {source.get('id')}.")


def cached_get(url: str) -> str:
    cached = _read_cache(url)
    if cached is not None:
        return cached
    body = http_get(url)
    _write_cache(url, body)
    return body


def http_get(url: str) -> str:
    if _http_get_impl is not None:
        return _http_get_impl(url)
    _respect_robots(url)
    _wait_for_host(url)
    headers = {
        "User-Agent": MARKET_USER_AGENT,
        "Accept": "application/json,application/rss+xml,application/xml,text/html;q=0.8,*/*;q=0.5",
    }
    try:
        with httpx.Client(timeout=FETCH_TIMEOUT, follow_redirects=True, headers=headers) as client:
            response = client.get(url)
    except httpx.TimeoutException as exc:
        raise RuntimeError(f"{url} nie odpowiedziało w czasie {FETCH_TIMEOUT:.0f} s.") from exc
    except httpx.HTTPError as exc:
        raise RuntimeError(f"{url} nie odpowiedziało: {exc}") from exc
    if response.status_code in {401, 403, 429}:
        raise RuntimeError(f"{url} zablokowało automatyczne pobranie (HTTP {response.status_code}).")
    if response.status_code != 200:
        raise RuntimeError(f"{url} zwróciło HTTP {response.status_code}.")
    content = response.content or b""
    if len(content) > MAX_BYTES:
        content = content[:MAX_BYTES]
    encoding = response.encoding or "utf-8"
    try:
        return content.decode(encoding, errors="replace")
    except LookupError:
        return content.decode("utf-8", errors="replace")


def parse_open_json(payload: str, *, source: dict) -> list[dict]:
    data = json.loads(payload)
    records = data.get("rekordy") if isinstance(data, dict) else data
    if not isinstance(records, list):
        raise RuntimeError("Zrzut JSON nie zawiera listy rekordów.")
    items = []
    for record in records:
        if not isinstance(record, dict):
            continue
        if record.get("pogladowe"):
            continue
        if record.get("wynikRozstrzygniety") is True:
            continue
        kind = str(record.get("rodzaj") or "")
        title = str(record.get("tytul") or "")
        if not _is_land(kind, title):
            continue
        source_url = (record.get("zrodloUrl") or record.get("url") or "").strip()
        if not source_url:
            continue
        catalog_url = (record.get("url") or "").strip() or None
        price = _as_float(record.get("cenaWywolawcza"))
        area = _as_float(record.get("powierzchniaM2"))
        gmina = _clean(record.get("gmina"))
        wojewodztwo = _clean(record.get("wojewodztwo"))
        location = ", ".join(part for part in (gmina, wojewodztwo) if part) or None
        items.append(
            _item(
                source,
                source_url=source_url,
                catalog_url=catalog_url,
                external_id=_clean(record.get("slug")),
                title=title or None,
                price_pln=price,
                area_m2=area,
                location_text=location,
                gmina=gmina,
                wojewodztwo=wojewodztwo,
                listed_at=_as_date(record.get("dataPublikacji")),
                teryt=extract_teryt(title),
            )
        )
    return items


def parse_rss_feed(payload: str, *, source: dict) -> list[dict]:
    blocks = re.findall(r"<item\b[^>]*>(.*?)</item>", payload or "", re.I | re.S)
    if not blocks:
        blocks = re.findall(r"<entry\b[^>]*>(.*?)</entry>", payload or "", re.I | re.S)
    items = []
    for block in blocks:
        title = _xml_text(block, "title")
        link = _xml_text(block, "guid") or _xml_text(block, "link") or _xml_attr(block, "link", "href")
        description = _xml_text(block, "description") or _xml_text(block, "summary") or ""
        categories = [_plain(match) for match in re.findall(r"<category\b[^>]*>(.*?)</category>", block, re.I | re.S)]
        kind = " ".join(categories)
        if not _is_land(kind, title or ""):
            continue
        url = _strip_tracking(urljoin(source["url"], link or ""))
        if not url:
            continue
        blob = f"{title or ''} {description}"
        parsed_price = extract_price_pln(blob)
        parsed_area = extract_area_m2(blob) or extract_area_m2(title or "")
        gmina = _gmina_from_rss(description, title or "")
        wojewodztwo = next((item for item in categories if (item or "").strip().lower() in VOIVODESHIPS), None)
        items.append(
            _item(
                source,
                source_url=url,
                catalog_url=url,
                external_id=url,
                title=title,
                price_pln=parsed_price,
                area_m2=parsed_area,
                location_text=", ".join(part for part in (gmina, wojewodztwo) if part) or None,
                gmina=gmina,
                wojewodztwo=wojewodztwo,
                listed_at=_rss_date(_xml_text(block, "pubDate") or _xml_text(block, "updated")),
                teryt=extract_teryt(blob),
            )
        )
    return items


def parse_html_cards(payload: str, *, source: dict, page_url: str) -> list[dict]:
    """Parser kart HTML do testów i ewentualnych źródeł, które kiedyś zostaną włączone."""
    items = []
    cards = re.findall(r"<article\b[^>]*>(.*?)</article>", payload or "", re.I | re.S)
    if not cards:
        cards = re.findall(r"<li\b[^>]*class=\"[^\"]*offer[^\"]*\"[^>]*>(.*?)</li>", payload or "", re.I | re.S)
    for card in cards:
        href = _first_href(card)
        if not href:
            continue
        url = urljoin(page_url, href)
        text = html_to_text(card)
        title = _anchor_text(card) or text.split("\n", 1)[0][:180]
        if not _is_land(text, title or ""):
            continue
        location = extract_location(text)
        items.append(
            _item(
                source,
                source_url=url,
                catalog_url=url,
                external_id=url,
                title=title,
                price_pln=extract_price_pln(text),
                area_m2=extract_area_m2(text),
                location_text=location.get("location_text"),
                gmina=location.get("gmina"),
                powiat=location.get("powiat"),
                listed_at=_html_date(card),
                teryt=extract_teryt(text),
            )
        )
    return items


def dedupe_key(item: dict) -> str:
    """Ta sama działka z JSON i RSS ma wspólny klucz, nawet gdy etykieta gminy się różni."""
    teryt = (item.get("teryt") or "").strip()
    price = _bucket(item.get("price_pln"), 100)
    area = _bucket(item.get("area_m2"), 10)
    if teryt:
        return f"teryt:{teryt}|{price}|{area}"
    title = _fold(item.get("title") or "")
    title = re.sub(r"[^a-z0-9]+", " ", title).strip()
    title = " ".join(title.split()[:12])
    if title and price != "-" and area != "-":
        return f"offer:{price}|{area}|{title}"
    place = _fold(item.get("gmina") or item.get("location_text") or "")
    return f"place:{place}|{price}|{area}|{title}"


def _item(source: dict, **fields: Any) -> dict:
    price = fields.get("price_pln")
    area = fields.get("area_m2")
    per_m2 = None
    if price is not None and area:
        try:
            if float(price) > 0 and float(area) > 0:
                per_m2 = round(float(price) / float(area), 2)
        except (TypeError, ValueError):
            per_m2 = None
    item = {
        "source_id": source["id"],
        "source_name": source["name"],
        "source_url": fields["source_url"],
        "catalog_url": fields.get("catalog_url"),
        "external_id": fields.get("external_id"),
        "title": fields.get("title"),
        "price_pln": price,
        "area_m2": area,
        "price_per_m2": per_m2,
        "location_text": fields.get("location_text"),
        "gmina": fields.get("gmina"),
        "powiat": fields.get("powiat"),
        "wojewodztwo": fields.get("wojewodztwo"),
        "teryt": fields.get("teryt"),
        "listed_at": fields.get("listed_at"),
        "attribution": source.get("attribution"),
    }
    item["dedupe_key"] = dedupe_key(item)
    return item


def _is_land(kind: str, title: str) -> bool:
    blob = f"{kind} {title}"
    if LAND_KIND_RE.search(blob):
        return True
    if SKIP_KIND_RE.search(kind or ""):
        return False
    return False


def _respect_robots(url: str) -> None:
    parsed = urlparse(url)
    host = f"{parsed.scheme}://{parsed.netloc}"
    if host not in _robots:
        parser = RobotFileParser()
        robots_url = host + "/robots.txt"
        try:
            with httpx.Client(timeout=4, follow_redirects=True, headers={"User-Agent": MARKET_USER_AGENT}) as client:
                response = client.get(robots_url)
            if response.status_code == 200 and response.text:
                parser.parse(response.text.splitlines())
                _robots[host] = parser
            else:
                _robots[host] = None
        except Exception:
            _robots[host] = None
    parser = _robots[host]
    if parser is None:
        return
    if not parser.can_fetch(MARKET_USER_AGENT, url):
        raise RuntimeError(f"{url} jest wyłączone w robots.txt.")


def _wait_for_host(url: str) -> None:
    host = urlparse(url).netloc
    with _host_lock:
        last = _host_last.get(host)
        now = time.monotonic()
        wait = 0.0 if last is None else HOST_GAP_SECONDS - (now - last)
        _host_last[host] = now + max(wait, 0)
    if wait > 0:
        time.sleep(wait)


def _read_cache(url: str) -> str | None:
    row = _memory_cache.get(url)
    if row and datetime.now(timezone.utc) - row["fetched_at"] < CACHE_TTL:
        return row["body"]
    try:
        from app.db import get_market_fetch_cache

        stored = get_market_fetch_cache(url)
    except Exception:
        stored = None
    if not stored:
        return None
    fetched = stored["fetched_at"]
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - fetched >= CACHE_TTL:
        return None
    _memory_cache[url] = {"body": stored["body"], "fetched_at": fetched, "content_hash": stored["content_hash"]}
    return stored["body"]


def _write_cache(url: str, body: str) -> None:
    digest = hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest()
    now = datetime.now(timezone.utc)
    _memory_cache[url] = {"body": body, "fetched_at": now, "content_hash": digest}
    try:
        from app.db import save_market_fetch_cache

        save_market_fetch_cache(url, digest, body)
    except Exception:
        log.info("Cache skanu rynku nie został zapisany dla %s.", urlparse(url).netloc)


def _xml_text(block: str, tag: str) -> str | None:
    match = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", block or "", re.I | re.S)
    if not match:
        return None
    return _plain(match.group(1))


def _xml_attr(block: str, tag: str, attr: str) -> str | None:
    match = re.search(rf"<{tag}\b[^>]*\b{attr}=[\"']([^\"']+)[\"']", block or "", re.I)
    if not match:
        return None
    return unescape(match.group(1)).strip() or None


def _plain(value: str) -> str:
    text = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", value or "", flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return unescape(re.sub(r"\s+", " ", text)).strip()


def _first_href(card: str) -> str | None:
    match = re.search(r'<a\b[^>]*href=["\']([^"\']+)["\']', card or "", re.I)
    return match.group(1).strip() if match else None


def _anchor_text(card: str) -> str | None:
    match = re.search(r"<a\b[^>]*>(.*?)</a>", card or "", re.I | re.S)
    if not match:
        return None
    return _plain(match.group(1)) or None


def _html_date(card: str) -> str | None:
    match = re.search(r'<time\b[^>]*datetime=["\']([^"\']+)["\']', card or "", re.I)
    if match:
        return _as_date(match.group(1))
    return None


def _gmina_from_rss(description: str, title: str) -> str | None:
    match = GMINA_IN_TEXT_RE.search(description or "")
    if match:
        return _normalize_gmina(match.group(1))
    match = GMINA_IN_TEXT_RE.search(title or "")
    if match:
        return _normalize_gmina(match.group(1))
    if "—" in (title or ""):
        tail = title.rsplit("—", 1)[-1].strip()
        tail = re.split(r"[,/]", tail, maxsplit=1)[0].strip()
        tail = re.sub(r"^(?:gm\.|gmina)\s*", "", tail, flags=re.I).strip()
        tail = re.sub(r"^(?:wiejska|miejska)\s+", "", tail, flags=re.I).strip()
        if tail and len(tail) <= 60:
            return tail
    return None


def _rss_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        return parsed.date().isoformat()
    except (TypeError, ValueError, IndexError):
        return _as_date(value)


def _as_date(value: Any) -> str | None:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    return None


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return number


def _clean(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _normalize_gmina(value: str | None) -> str | None:
    text = (value or "").strip(" .,")
    text = re.sub(r"^(?:wiejska|miejska)\s+", "", text, flags=re.I).strip()
    return text or None


def _short_place(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    return text.split()[0][:80]


def _strip_tracking(url: str) -> str:
    parsed = urlparse(url)
    if not parsed.scheme:
        return url
    return parsed._replace(query="", fragment="").geturl()


def _bucket(value: Any, step: int) -> str:
    if value is None:
        return "-"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "-"
    return str(int(round(number / step) * step))


def _fold(value: str) -> str:
    table = str.maketrans("ąćęłńóśźż", "acelnoszz")
    return (value or "").lower().translate(table)
