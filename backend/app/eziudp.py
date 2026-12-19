"""Odkrywanie gminnych usług WMS/WFS w rejestrze EZiUDP GUGiK.

Wynik jest cache'owany per 6-cyfrowy TERYT gminy, żeby kafelki mapy
nie odpytywały rejestru przy każdym żądaniu.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import threading
import time
from html.parser import HTMLParser
from urllib.parse import urlparse, urlunparse

import httpx

from app.config import EZIUDP_API_URL, EZIUDP_URL, HTTP_TIMEOUT, USER_AGENT

log = logging.getLogger(__name__)

CACHE_TTL_S = 6 * 60 * 60
_CACHE: dict[str, tuple[float, dict]] = {}
_LOCK = threading.Lock()

_GMINA_RE = re.compile(r"^(\d{6})")


def gmina_teryt_from_parcel(teryt: str | None) -> str | None:
    if not teryt:
        return None
    match = _GMINA_RE.match(teryt.strip())
    return match.group(1) if match else None


def discover_gmina_services(gmina_teryt: str, *, http: httpx.Client | None = None) -> dict:
    """Zwraca adresy WMS/WFS dla EMUiA, MPZP i POG. Puste pola = brak usługi."""
    code = _clean_gmina(gmina_teryt)
    now = time.time()
    with _LOCK:
        cached = _CACHE.get(code)
        if cached and now - cached[0] < CACHE_TTL_S:
            return dict(cached[1])
    parsed = _fetch_services(code, http=http)
    with _LOCK:
        _CACHE[code] = (now, parsed)
    return dict(parsed)


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def parse_eziudp_payload(payload: str, *, gmina_teryt: str | None = None) -> dict:
    """Przyjmuje JSON API, CSV albo HTML tabeli EZiUDP."""
    text = (payload or "").strip()
    if not text:
        return parse_eziudp_html("", gmina_teryt=gmina_teryt)
    if text.startswith("{") or text.startswith("["):
        return parse_eziudp_json(text, gmina_teryt=gmina_teryt)
    if "Usługa Przeglądania" in text or text.startswith('"Numer"') or text.startswith("Numer;"):
        return parse_eziudp_csv(text, gmina_teryt=gmina_teryt)
    return parse_eziudp_html(text, gmina_teryt=gmina_teryt)


def parse_eziudp_json(text: str, *, gmina_teryt: str | None = None) -> dict:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return parse_eziudp_html("", gmina_teryt=gmina_teryt)
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        rows = []
    parsed_rows = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        services = item.get("uslugi") if isinstance(item.get("uslugi"), dict) else {}
        wms_field = services.get("przegladania") or item.get("przegladania") or item.get("usluga_przegladania")
        wfs_field = services.get("pobierania") or item.get("pobierania") or item.get("usluga_pobierania")
        parsed_rows.append(
            {
                "name": item.get("zbior") or item.get("nazwa") or "",
                "wms_hrefs": _urls_from_service_field(wms_field),
                "wfs_hrefs": _urls_from_service_field(wfs_field),
                "wms_text": str(wms_field or ""),
                "wfs_text": str(wfs_field or ""),
            }
        )
    return _services_from_rows(parsed_rows, gmina_teryt=gmina_teryt)


def parse_eziudp_csv(text: str, *, gmina_teryt: str | None = None) -> dict:
    sample = text.lstrip("\ufeff")
    dialect = csv.excel
    dialect.delimiter = ";" if sample.splitlines()[0].count(";") >= sample.splitlines()[0].count(",") else ","
    reader = csv.DictReader(io.StringIO(sample), dialect=dialect)
    parsed_rows = []
    for item in reader:
        parsed_rows.append(
            {
                "name": item.get("Zbiór") or item.get("zbior") or "",
                "wms_hrefs": _urls_from_service_field(item.get("Usługa Przeglądania") or item.get("przegladania")),
                "wfs_hrefs": _urls_from_service_field(item.get("Usługa Pobierania") or item.get("pobierania")),
                "wms_text": item.get("Usługa Przeglądania") or "",
                "wfs_text": item.get("Usługa Pobierania") or "",
            }
        )
    return _services_from_rows(parsed_rows, gmina_teryt=gmina_teryt)


def parse_eziudp_html(html: str, *, gmina_teryt: str | None = None) -> dict:
    """Wyciąga usługi z tabeli EZiUDP. Działa też na HTML z tagami <wbr>."""
    rows = _TableParser.parse(html or "")
    return _services_from_rows(rows, gmina_teryt=gmina_teryt)


def _services_from_rows(rows: list[dict], *, gmina_teryt: str | None) -> dict:
    result = {
        "gmina_teryt": gmina_teryt,
        "emuia": _empty_service(),
        "mpzp": _empty_service(),
        "pog": _empty_service(),
        "sui_kzp": _empty_service(),
        "rows": len(rows),
    }
    for row in rows:
        kind = _classify_dataset(row.get("name") or "")
        if not kind:
            continue
        wms = _first_service_url(row.get("wms_hrefs") or [], row.get("wms_text") or "")
        wfs = _first_wfs_url(row.get("wfs_hrefs") or [], row.get("wfs_text") or "")
        current = result[kind]
        if wms and not current.get("wms"):
            current["wms"] = wms
        if wfs and not current.get("wfs"):
            current["wfs"] = wfs
        if row.get("name") and not current.get("name"):
            current["name"] = row["name"]
        current["available"] = bool(current.get("wms") or current.get("wfs"))
    return result


def _empty_service() -> dict:
    return {"available": False, "wms": None, "wfs": None, "name": None}


def _clean_gmina(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) < 6:
        raise ValueError("Podaj 6-cyfrowy kod TERYT gminy.")
    return digits[:6]


def _fetch_services(gmina_teryt: str, *, http: httpx.Client | None) -> dict:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json,text/csv,text/html,*/*"}
    attempts = [
        (EZIUDP_API_URL, {"teryt": gmina_teryt, "format": "json"}),
        (EZIUDP_API_URL, {"teryt": gmina_teryt, "format": "csv"}),
        (EZIUDP_URL, {"teryt": gmina_teryt}),
    ]
    last_error = None
    owns_client = http is None
    client = http or httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=True, headers=headers)
    try:
        for url, params in attempts:
            try:
                response = client.get(url, params=params, timeout=HTTP_TIMEOUT, headers=headers)
                response.raise_for_status()
                response.encoding = "utf-8"
                parsed = parse_eziudp_payload(response.text, gmina_teryt=gmina_teryt)
                if parsed["emuia"]["available"] or parsed["mpzp"]["available"] or parsed["pog"]["available"] or parsed["rows"]:
                    return parsed
            except Exception as exc:
                last_error = exc
                log.info("EZiUDP %s niedostępne dla %s: %s", url, gmina_teryt, exc)
    finally:
        if owns_client:
            client.close()
    if last_error:
        log.info("EZiUDP bez usług dla %s: %s", gmina_teryt, last_error)
    return parse_eziudp_html("", gmina_teryt=gmina_teryt)


def _classify_dataset(name: str) -> str | None:
    text = _norm(name)
    if not text:
        return None
    if "emuia" in text or "miejscowosci ulic i adresow" in text or "ewidencja miejscowosci" in text:
        return "emuia"
    if "planu ogolnego" in text or re.search(r"\bpog\b", text):
        return "pog"
    if "studium" in text or "suikzp" in text:
        return "sui_kzp"
    if "mpzp" in text or "miejscowych planow" in text:
        return "mpzp"
    return None


def _first_service_url(hrefs: list[str], text: str) -> str | None:
    for href in hrefs:
        cleaned = _clean_service_url(href)
        if cleaned:
            return cleaned
    for match in re.finditer(r"https?://[^\s<>\",]+", text or ""):
        cleaned = _clean_service_url(match.group(0))
        if cleaned:
            return cleaned
    return None


def _first_wfs_url(hrefs: list[str], text: str) -> str | None:
    preferred = []
    fallback = []
    for href in list(hrefs) + re.findall(r"https?://[^\s<>\",]+", text or ""):
        cleaned = _clean_service_url(href)
        if not cleaned:
            continue
        lowered = cleaned.lower()
        if "atom" in lowered:
            fallback.append(cleaned)
        else:
            preferred.append(cleaned)
    if preferred:
        return preferred[0]
    return fallback[0] if fallback else None


def _urls_from_service_field(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        urls = []
        for item in value:
            urls.extend(_urls_from_service_field(item))
        return urls
    text = str(value)
    found = re.findall(r"https?://[^\s<>\",]+", text)
    return found


def _clean_service_url(url: str) -> str | None:
    raw = (url or "").strip()
    if not raw:
        return None
    raw = raw.replace("&amp;", "&")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    # GetCapabilities w linku EZiUDP — do WMS/WFS zostawiamy sam endpoint.
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))


def _norm(value: str) -> str:
    table = str.maketrans("ąćęłńóśźż", "acelnoszz")
    return re.sub(r"\s+", " ", (value or "").lower().translate(table)).strip()


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict] = []
        self._in_tr = False
        self._in_td = False
        self._col = ""
        self._cell_text: list[str] = []
        self._cell_hrefs: list[str] = []
        self._row: dict = {}

    @classmethod
    def parse(cls, html: str) -> list[dict]:
        parser = cls()
        try:
            parser.feed(html)
            parser.close()
        except Exception:
            return parser.rows
        return parser.rows

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {key: (value or "") for key, value in attrs}
        if tag == "tr":
            self._in_tr = True
            self._row = {"name": "", "wms_hrefs": [], "wfs_hrefs": [], "wms_text": "", "wfs_text": ""}
        elif tag == "td" and self._in_tr:
            self._in_td = True
            self._col = ad.get("data-col") or ""
            self._cell_text = []
            self._cell_hrefs = []
        elif tag == "a" and self._in_td:
            href = ad.get("href") or ""
            if href:
                self._cell_hrefs.append(href)

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._in_td:
            text = re.sub(r"\s+", " ", "".join(self._cell_text)).strip()
            col = self._col
            if col in {"zbior", "nazwa"} or (not self._row.get("name") and "zbiór" in text.lower()):
                if col == "zbior" or "danych przestrzennych" in text.lower() or "ewidencja" in text.lower():
                    self._row["name"] = text
            if col == "przegladania" or text.upper().startswith("WMS"):
                self._row["wms_text"] = text
                self._row["wms_hrefs"].extend(self._cell_hrefs)
            if col == "pobierania" or text.upper().startswith("WFS"):
                self._row["wfs_text"] = text
                self._row["wfs_hrefs"].extend(self._cell_hrefs)
            if not col and not self._row.get("name") and len(text) > 12:
                # Starszy układ tabeli bez data-col: nazwa zbioru jest zwykle najdłuższą komórką opisową.
                if any(token in _norm(text) for token in ("mpzp", "pog", "emuia", "planu ogolnego", "miejscow")):
                    self._row["name"] = text
            self._in_td = False
        elif tag == "tr" and self._in_tr:
            if self._row.get("name") or self._row.get("wms_hrefs") or self._row.get("wfs_hrefs"):
                self.rows.append(self._row)
            self._in_tr = False

    def handle_data(self, data: str) -> None:
        if self._in_td:
            self._cell_text.append(data)
