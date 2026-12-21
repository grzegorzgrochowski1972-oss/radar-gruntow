"""Przetargi publiczne z KOWR i BIP.

Portal ofert KOWR (nieruchomoscikowr.gov.pl) odrzuca zwykłe pobranie (Incapsula),
więc harmonogram bierzemy ze strony OT Warszawa na gov.pl, z pliku PDF podlinkowanego
jako aktualny harmonogram. BIP gmin nie ma jednego API. Parser bierze tylko ogłoszenia,
w których tytuł mówi o sprzedaży działki albo gruntu. Cena, termin i TERYT trafiają
na listę wyłącznie wtedy, gdy są w tekście. Ogłoszeń z Otodom i OLX nie pobieramy.
"""

from __future__ import annotations

import html
import io
import re
from datetime import datetime, timedelta, timezone
from typing import Protocol
from urllib.parse import urljoin

import httpx

from app.config import USER_AGENT

KOWR_PAGE = "https://www.gov.pl/web/kowr/ot-warszawa2"
GROJEC_TENDERS = "https://bip.grojecmiasto.pl/wiadomosci/15329/przetargi_na_nieruchomosci"
GROJEC_LISTS = "https://bip.grojecmiasto.pl/struktura/1/3013/dokumenty/15330/lista/1"
TERYT_RE = re.compile(r"\b\d{6}_\d\.\d{4}\.\d+(?:/\d+)?\b")
PRICE_RE = re.compile(r"(\d{1,3}(?:[ \u00a0]\d{3})*,\d{2})\s*zł", re.IGNORECASE)
ROW_SPLIT = re.compile(r"(?m)(?=^\d+\s+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}\b)")
ROW_START = re.compile(r"^(\d+)\s+(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\b(.*)$", re.S)
COUNTY_RE = re.compile(r"\b([A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż]+(?:ski|cki))\b")
NOTICE_RE = re.compile(r"\b[A-Z]{1,3}/\d{2,4}/[A-Z0-9]+/\d{4}\b")
ANCHOR_RE = re.compile(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.I | re.S)
AREA_PRICE_RE = re.compile(
    r"(\d+,\d+)\s+(\d{1,3}(?:[ \u00a0]\d{3})*,\d{2})\s*zł",
    re.IGNORECASE,
)
_CACHE: dict[str, tuple[datetime, list[dict]]] = {}
_CACHE_TTL = timedelta(minutes=15)


class TenderProvider(Protocol):
    id: str
    name: str

    def fetch(self) -> list[dict]:
        """Zwróć ogłoszenia albo rzuć wyjątek, gdy źródło jest niedostępne."""


class KowrScheduleProvider:
    id = "kowr-ot-warszawa"
    name = "KOWR OT Warszawa — harmonogram"

    def fetch(self) -> list[dict]:
        cached = _cached(self.id)
        if cached is not None:
            return cached
        page = _get_text(KOWR_PAGE)
        pdf_url = harmonogram_pdf_url(page, KOWR_PAGE)
        if not pdf_url:
            raise RuntimeError("Na stronie OT Warszawa nie ma linku do aktualnego harmonogramu PDF.")
        payload = _get_bytes(pdf_url)
        text = pdf_text(payload)
        items = parse_kowr_schedule(text, source_url=pdf_url, source_name=self.name)
        _CACHE[self.id] = (datetime.now(timezone.utc), items)
        return items


class BipLandSalesProvider:
    """Lista HTML. Zostawia tylko tytuły o sprzedaży działki albo gruntu."""

    def __init__(self, provider_id: str, name: str, url: str):
        self.id = provider_id
        self.name = name
        self.url = url

    def fetch(self) -> list[dict]:
        cached = _cached(self.id)
        if cached is not None:
            return cached
        page = _get_text(self.url)
        items = parse_bip_land_sales(page, page_url=self.url, source_name=self.name)
        _CACHE[self.id] = (datetime.now(timezone.utc), items)
        return items


PROVIDERS: list[TenderProvider] = [
    KowrScheduleProvider(),
    BipLandSalesProvider("bip-grojec-przetargi", "BIP Gmina i Miasto Grójec — przetargi", GROJEC_TENDERS),
    BipLandSalesProvider("bip-grojec-wykazy", "BIP Gmina i Miasto Grójec — wykazy", GROJEC_LISTS),
]

PUBLIC_LINKS = [
    {
        "title": "KOWR OT Warszawa — harmonogramy na gov.pl",
        "url": KOWR_PAGE,
        "note": "Aktualny plik PDF z terminami i cenami wywoławczymi. Portal nieruchomoscikowr.gov.pl blokuje automatyczne pobranie.",
    },
    {
        "title": "KOWR — serwis gov.pl",
        "url": "https://www.gov.pl/web/kowr",
        "note": "Ogłoszenia oddziałów terenowych. To nie jest lista zmyślonych przetargów.",
    },
    {
        "title": "Działki w zasobie KOWR (WMS GUGiK)",
        "url": "https://mapy.geoportal.gov.pl/wss/ext/kowr",
        "note": "Warstwa mówi, czy działka jest w zasobie, a nie czy jest wystawiona na przetarg.",
    },
    {
        "title": "BIP Gmina i Miasto Grójec — przetargi na nieruchomości",
        "url": GROJEC_TENDERS,
        "note": "Powiat grójecki. Na listę trafia tylko ogłoszenie, którego tytuł mówi o sprzedaży działki albo gruntu.",
    },
    {
        "title": "BIP Gmina i Miasto Grójec — wykazy nieruchomości",
        "url": GROJEC_LISTS,
        "note": "Wykaz to jeszcze nie przetarg. Sprzedaż gruntu jest pokazywana tylko, gdy tytuł ją nazywa.",
    },
    {
        "title": "BIP Powiat Grójecki",
        "url": "https://bip.grojec.pl/",
        "note": "Biuletyn powiatu. Pozycje nie są stąd wczytywane automatycznie, bo ogłoszenia nie są jedną tabelą gruntów.",
    },
    {
        "title": "BIP Warszawa",
        "url": "https://bip.warszawa.pl/",
        "note": "Serwis nie oddał treści przy automatycznym pobraniu. Ogłoszenia nie są uzupełniane z innych stron.",
    },
    {
        "title": "BIP Piaseczno",
        "url": "https://bip.piaseczno.eu/",
        "note": "Biuletyn gminy w obszarze startowym. Sprzedaż gruntów jest w dziale gospodarowania mieniem.",
    },
    {
        "title": "BIP Pruszków",
        "url": "https://bip.pruszkow.pl/",
        "note": "Biuletyn gminy w obszarze startowym.",
    },
    {
        "title": "BIP Grodzisk Mazowiecki",
        "url": "https://bip.grodzisk.pl/",
        "note": "Biuletyn gminy w obszarze startowym.",
    },
    {
        "title": "BIP Otwock",
        "url": "https://bip.otwock.pl/",
        "note": "Biuletyn gminy w obszarze startowym.",
    },
    {
        "title": "BIP Legionowo",
        "url": "https://bip.legionowo.pl/",
        "note": "Biuletyn gminy w obszarze startowym.",
    },
]


def tender_status() -> dict:
    items: list[dict] = []
    errors: list[dict] = []
    for provider in PROVIDERS:
        try:
            items.extend(provider.fetch())
        except Exception as exc:
            errors.append({"id": provider.id, "name": provider.name, "error": str(exc)})
    if items:
        message = (
            "Pobrano ogłoszenia, które dało się odczytać ze stron publicznych KOWR i BIP. "
            "Cena wywoławcza i termin są tylko wtedy, gdy były w ogłoszeniu. "
            "Identyfikator działki jest dopisywany tylko, gdy pełny TERYT jest w tekście. "
            "Ogłoszenia z Otodom ani OLX nie są pobierane."
        )
    elif errors:
        names = ", ".join(item["name"] for item in errors)
        message = (
            f"Automatyczne pobranie nie doszło do skutku ({names}). "
            "Lista jest pusta — ogłoszenia nie są wstawiane z głowy. Niżej są publiczne linki."
        )
    else:
        message = (
            "Podłączone strony nie miały ogłoszenia sprzedaży gruntu, które dałoby się odczytać. "
            "Lista jest pusta. Niżej są publiczne linki do BIP i KOWR."
        )
    return {
        "status": "ok" if items else "empty",
        "message": message,
        "links": PUBLIC_LINKS,
        "items": items,
        "errors": errors,
        "how_to_extend": (
            "Dodaj klasę z metodą fetch() w app/tenders.py i wstaw ją do listy PROVIDERS. "
            "Zwracaj tylko pola odczytane z ogłoszenia: url, title, price_total, area_m2, "
            "teryt, deadline, source_name."
        ),
    }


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
        day, clock = match.group(2), match.group(3)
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
        area_m2 = _area_before_price(flat)
        items.append(
            {
                "title": title,
                "url": source_url,
                "source_name": source_name,
                "price_total": price,
                "area_m2": area_m2,
                "teryt": _teryt(flat),
                "deadline": f"{day} {clock}",
                "county": county,
            }
        )
    return items


def parse_bip_land_sales(page_html: str, *, page_url: str, source_name: str) -> list[dict]:
    items = []
    seen = set()
    for href, raw in _anchors(page_html):
        title = _plain(raw)
        if not _is_land_sale(title):
            continue
        url = urljoin(page_url, href)
        if not url.startswith("https://") or _blocked_host(url):
            continue
        if url in seen:
            continue
        seen.add(url)
        items.append(
            {
                "title": title,
                "url": url,
                "source_name": source_name,
                "price_total": _price_pln(title),
                "area_m2": None,
                "teryt": _teryt(title),
                "deadline": _date_phrase(title),
                "county": None,
            }
        )
    return items


def pdf_text(payload: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(payload))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _is_land_sale(title: str) -> bool:
    text = title.lower()
    if any(word in text for word in ("wynajem", "najem", "samoch", "dzierżaw", "dzierzaw", "lokal użytkow", "lokal uzytkow")):
        return False
    has_land = any(word in text for word in ("dział", "dzial", "grunt"))
    has_sale = "sprzeda" in text
    return has_land and has_sale


def _blocked_host(url: str) -> bool:
    host = url.lower()
    return "otodom." in host or "olx." in host


def _teryt(text: str) -> str | None:
    match = TERYT_RE.search(text or "")
    return match.group(0) if match else None


def _price_pln(text: str) -> float | None:
    match = PRICE_RE.search(text or "")
    if not match:
        return None
    raw = match.group(1).replace("\u00a0", " ").replace(" ", "").replace(",", ".")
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


def _date_phrase(text: str) -> str | None:
    match = re.search(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", text or "")
    if not match:
        return None
    day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
    try:
        return datetime(year, month, day).date().isoformat()
    except ValueError:
        return None


def _anchors(page_html: str):
    return ANCHOR_RE.findall(page_html or "")


def _plain(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value or "")
    text = html.unescape(text).replace("\u200b", "")
    return re.sub(r"\s+", " ", text).strip()


def _cached(provider_id: str) -> list[dict] | None:
    hit = _CACHE.get(provider_id)
    if not hit:
        return None
    stamp, items = hit
    if datetime.now(timezone.utc) - stamp > _CACHE_TTL:
        return None
    return items


def _get_text(url: str) -> str:
    response = _http_get(url)
    response.encoding = response.encoding or "utf-8"
    return response.text


def _get_bytes(url: str) -> bytes:
    return _http_get(url).content


def _http_get(url: str) -> httpx.Response:
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/pdf,*/*"}
    with httpx.Client(timeout=12, follow_redirects=True, headers=headers) as client:
        response = client.get(url)
    if response.status_code != 200 or not response.content:
        raise RuntimeError(f"{url} zwróciło HTTP {response.status_code}.")
    if b"Incapsula" in response.content[:400] or b"_Incapsula_Resource" in response.content[:500]:
        raise RuntimeError(f"{url} zablokowało automatyczne pobranie.")
    return response
