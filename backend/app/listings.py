"""Ocena ogłoszeń wklejonych przez użytkownika. Bez crawlowania portali."""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
from html import unescape
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from app.config import USER_AGENT
from app.valuation import OPPORTUNITY_DISCOUNT_PCT, compare_asking_price, quantile

log = logging.getLogger(__name__)

LISTING_FETCH_TIMEOUT = 8.0
LISTING_MAX_BYTES = 1_500_000
LISTING_MAX_REDIRECTS = 3
NO_RCN_LOCATION = (
    "Brak wystarczających danych RCN dla tej lokalizacji — wpisz TERYT działki, żeby porównać"
)
SANITY_NOTE = "Cena lub powierzchnia wymaga sprawdzenia w ogłoszeniu"
# Ten sam przedział co przy przetargach: stawka poza nim nie idzie do porównania z RCN.
MIN_PLAUSIBLE_PER_M2 = 0.5
MAX_PLAUSIBLE_PER_M2 = 20000
BLOCKED_FETCH_MESSAGE = (
    "Portal zablokował automatyczne pobranie tej strony. "
    "Wklej treść ogłoszenia albo treść alertu — tekst zostanie oceniony bez zgadywania danych."
)

TERYT_FIND_RE = re.compile(r"\b(\d{6}_\d\.\d{4}\.[0-9]+(?:/[0-9]+)?)\b")
URL_FIND_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
PORTAL_HOST_RE = re.compile(
    r"(?:^|\.)((?:olx|otodom|gratka|morizon|domiporta|adresowo|nieruchomosci-online|sprzedajemy)\.[a-z.]+)$",
    re.I,
)

_PRICE_TYS_RE = re.compile(
    r"(?<![\d,.])(\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d+)?|\d+(?:[.,]\d+)?)\s*tys\.?\s*(?:zł|zl|pln)\b",
    re.I,
)
_PRICE_MLN_RE = re.compile(
    r"(?<![\d,.])(\d{1,3}(?:[.,]\d+)?)\s*mln\.?\s*(?:zł|zl|pln)\b",
    re.I,
)
_PRICE_PLAIN_RE = re.compile(
    r"(?<![\d,.])(\d{1,3}(?:[ \u00a0.]\d{3})+(?:[.,]\d{1,2})?|\d{4,}(?:[.,]\d{1,2})?)\s*(?:zł|zl|pln)\b(?!\s*/)",
    re.I,
)
_PRICE_PER_M2_RE = re.compile(
    r"(?<![\d,.])(\d{1,3}(?:[ \u00a0.]\d{3})*(?:[.,]\d+)?|\d+(?:[.,]\d+)?)\s*(?:zł|zl|pln)\s*/\s*m",
    re.I,
)

_AREA_HA_RE = re.compile(
    r"(?<![\d,.])(\d+(?:[.,]\d+)?)\s*(?:ha|hektar(?:y|ów|ow)?)\b",
    re.I,
)
_AREA_AR_RE = re.compile(
    r"(?<![\d,.])(\d+(?:[.,]\d+)?)\s*(?:a|ar|ary|arów|arow)\b",
    re.I,
)
_AREA_M2_RE = re.compile(
    r"(?<![\d,.])(\d{1,3}(?:[ \u00a0.]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)\s*(?:m²|m2|m\^2|metr(?:y|ów|ow)?\s*kwadratow\w*)\b",
    re.I,
)

_GMINA_RE = re.compile(
    r"(?:gmina|gm\.)\s+([A-ZĄĆĘŁŃÓŚŹŻ][\wĄĆĘŁŃÓŚŹŻąćęłńóśźż\- ]{1,40})",
    re.I,
)
_POWIAT_RE = re.compile(
    r"(?:powiat|pow\.)\s+([A-ZĄĆĘŁŃÓŚŹŻ][\wĄĆĘŁŃÓŚŹŻąćęłńóśźż\- ]{1,40})",
    re.I,
)
_MIEJSCOWOSC_RE = re.compile(
    r"(?:miejscowość|miejscowosc|m\.)\s+([A-ZĄĆĘŁŃÓŚŹŻ][\wĄĆĘŁŃÓŚŹŻąćęłńóśźż\- ]{1,40})",
    re.I,
)
_LOCATION_LINE_RE = re.compile(
    r"(?:lokalizacja|położenie|polozenie)\s*[:\-]\s*(.+)",
    re.I,
)

AGENCY_SIGNALS = (
    "biuro nieruchomości",
    "biuro nieruchomosci",
    "pośrednik",
    "posrednik",
    "agencja nieruchomości",
    "agencja nieruchomosci",
    "agencja",
    "prowizja",
    "nr oferty",
    "numer oferty",
    "nr. oferty",
    "licencja",
    "umowa na wyłączność",
    "umowa na wylacznosc",
    "zapraszamy do kontaktu z naszym biurem",
    "oferta biura",
    "pośrednictwo",
    "posrednictwo",
)
PRIVATE_SIGNALS = (
    "bezpośrednio",
    "bezposrednio",
    "od właściciela",
    "od wlasciciela",
    "osoba prywatna",
    "bez pośredników",
    "bez posrednikow",
    "brak prowizji",
    "bez prowizji",
    "ogłoszenie prywatne",
    "ogloszenie prywatne",
    "sprzedam bez pośredników",
    "prywatne / bez pośredników",
)

_BLOCKED_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home")
_CHALLENGE_MARKERS = (
    "cf-browser-verification",
    "cf-challenge",
    "just a moment",
    "attention required",
    "checking your browser",
    "enable javascript and cookies",
    "captcha",
    "access denied",
)


class ListingUrlError(ValueError):
    """Adres nie nadaje się do jednorazowego pobrania."""


class ListingFetchError(RuntimeError):
    """Pobranie strony się nie udało albo portal je zablokował."""

    def __init__(self, message: str, *, blocked: bool = False, status_code: int | None = None):
        super().__init__(message)
        self.blocked = blocked
        self.status_code = status_code


def parse_polish_number(raw: str) -> float | None:
    text = (raw or "").strip().replace("\u00a0", " ").replace(" ", "")
    if not text:
        return None
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        left, _, right = text.partition(",")
        if len(right) == 3 and left.isdigit() and len(left) <= 3:
            text = left + right
        else:
            text = left + "." + right
    elif text.count(".") > 1:
        text = text.replace(".", "")
    elif "." in text:
        left, _, right = text.partition(".")
        if len(right) == 3 and left.isdigit() and len(left) <= 3:
            text = left + right
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


def extract_price_pln(text: str) -> float | None:
    blob = text or ""
    for match in _PRICE_MLN_RE.finditer(blob):
        number = parse_polish_number(match.group(1))
        if number is not None and number > 0:
            return round(number * 1_000_000, 2)
    for match in _PRICE_TYS_RE.finditer(blob):
        number = parse_polish_number(match.group(1))
        if number is not None and number > 0:
            return round(number * 1_000, 2)
    candidates: list[float] = []
    for match in _PRICE_PLAIN_RE.finditer(blob):
        number = parse_polish_number(match.group(1))
        if number is None or number <= 0:
            continue
        window = blob[max(0, match.start() - 12) : match.end() + 8].lower()
        if "/m" in window or "za m" in window:
            continue
        candidates.append(number)
    if not candidates:
        return None
    # Cena całkowita działki jest zwykle największą kwotą w zł, nie stawką za metr.
    return round(max(candidates), 2)


def extract_area_m2(text: str) -> float | None:
    blob = text or ""
    m2_match = _AREA_M2_RE.search(blob)
    if m2_match:
        number = parse_polish_number(m2_match.group(1))
        if number is not None and number > 0:
            return round(number, 2)
    ha_match = _AREA_HA_RE.search(blob)
    if ha_match:
        number = parse_polish_number(ha_match.group(1))
        if number is not None and number > 0:
            return round(number * 10_000, 2)
    ar_match = _AREA_AR_RE.search(blob)
    if ar_match:
        number = parse_polish_number(ar_match.group(1))
        if number is not None and number > 0:
            return round(number * 100, 2)
    return None


def extract_teryt(text: str) -> str | None:
    match = TERYT_FIND_RE.search(text or "")
    return match.group(1) if match else None


def extract_source_url(text: str) -> str | None:
    for match in URL_FIND_RE.finditer(text or ""):
        url = match.group(0).rstrip(").,;]")
        host = (urlparse(url).hostname or "").lower()
        if PORTAL_HOST_RE.search(host) or host:
            return url
    return None


def extract_location(text: str) -> dict[str, str | None]:
    blob = text or ""
    miejscowosc = _clean_place(_first_group(_MIEJSCOWOSC_RE, blob))
    gmina = _clean_place(_first_group(_GMINA_RE, blob))
    powiat = _clean_place(_first_group(_POWIAT_RE, blob))
    line = _first_group(_LOCATION_LINE_RE, blob)
    if line:
        line = _clean_place(line.split("\n", 1)[0])
        if line and not miejscowosc:
            miejscowosc = line.split(",")[0].strip() or miejscowosc
        if line and not gmina:
            gmina_guess = _first_group(_GMINA_RE, line)
            if gmina_guess:
                gmina = _clean_place(gmina_guess)
        if line and not powiat:
            powiat_guess = _first_group(_POWIAT_RE, line)
            if powiat_guess:
                powiat = _clean_place(powiat_guess)
    parts = [item for item in (miejscowosc, gmina, powiat) if item]
    location_text = ", ".join(dict.fromkeys(parts)) if parts else (line or None)
    return {
        "miejscowosc": miejscowosc,
        "gmina": gmina,
        "powiat": powiat,
        "location_text": location_text,
    }


def classify_seller(text: str) -> dict[str, Any]:
    blob = _fold(text or "")
    private_hits = [signal for signal in PRIVATE_SIGNALS if _has_signal(blob, signal)]
    agency_hits = []
    for signal in AGENCY_SIGNALS:
        folded = _fold(signal)
        if not _has_signal(blob, signal):
            continue
        if folded == "prowizja" and ("brak prowizji" in blob or "bez prowizji" in blob):
            continue
        if folded in {"posrednik", "agencja"} and (
            "bez posrednikow" in blob or "bez posrednika" in blob
        ):
            continue
        if folded == "agencja" and (
            "agencja nieruchomosci" in blob or "biuro nieruchomosci" in blob
        ):
            continue
        agency_hits.append(signal)
    private_hits = _unique_signals(private_hits)
    agency_hits = _unique_signals(agency_hits)
    if agency_hits and not private_hits:
        status = "biuro"
        explanation = "Prawdopodobnie biuro: " + ", ".join(agency_hits) + "."
    elif private_hits and not agency_hits:
        status = "prywatne"
        explanation = "Sygnały oferty prywatnej: " + ", ".join(private_hits) + "."
    elif private_hits and agency_hits:
        status = "do_potwierdzenia"
        explanation = (
            "Są jednocześnie sygnały prywatne ("
            + ", ".join(private_hits)
            + ") i biura ("
            + ", ".join(agency_hits)
            + "). Potwierdź sprzedawcę przed decyzją."
        )
    else:
        status = "do_potwierdzenia"
        explanation = "W tekście nie ma wyraźnego sygnału, czy to oferta prywatna, czy biuro."
    return {
        "seller_type": status,
        "seller_signals": private_hits + agency_hits,
        "seller_explanation": explanation,
        "private_signals": private_hits,
        "agency_signals": agency_hits,
    }


def parse_listing_text(text: str, *, source_url: str | None = None, title: str | None = None) -> dict:
    blob = (text or "").strip()
    location = extract_location(blob)
    price = extract_price_pln(blob)
    area = extract_area_m2(blob)
    teryt = extract_teryt(blob)
    url = source_url or extract_source_url(blob)
    seller = classify_seller(blob)
    guessed_title = title or _guess_title(blob)
    per_m2 = None
    if price is not None and area is not None and area > 0:
        per_m2 = round(price / area, 2)
    excerpt = re.sub(r"\s+", " ", blob)[:500] or None
    return {
        "title": guessed_title,
        "source_url": url,
        "price_pln": price,
        "area_m2": area,
        "price_per_m2": per_m2,
        "teryt": teryt,
        "location_text": location["location_text"],
        "miejscowosc": location["miejscowosc"],
        "gmina": location["gmina"],
        "powiat": location["powiat"],
        "raw_excerpt": excerpt,
        **seller,
    }


def split_listing_blocks(text: str) -> list[str]:
    blob = (text or "").replace("\r\n", "\n").strip()
    if not blob:
        return []
    urls = []
    for match in URL_FIND_RE.finditer(blob):
        url = match.group(0).rstrip(").,;]")
        host = (urlparse(url).hostname or "").lower()
        if PORTAL_HOST_RE.search(host):
            urls.append((match.start(), url))
    if len(urls) >= 2:
        blocks = []
        for index, (start, url) in enumerate(urls):
            if index == 0:
                chunk_start = 0
            else:
                prev_start, prev_url = urls[index - 1]
                chunk_start = prev_start + len(prev_url)
            chunk_end = start + len(url)
            chunk = blob[chunk_start:chunk_end].strip()
            if chunk:
                blocks.append(chunk)
        if blocks:
            return blocks
    parts = [part.strip() for part in re.split(r"\n\s*\n", blob) if part.strip()]
    priced = [part for part in parts if extract_price_pln(part) is not None]
    if len(priced) >= 2:
        return priced
    return [blob]


def parse_listings(text: str, *, source_url: str | None = None, title: str | None = None) -> list[dict]:
    blocks = split_listing_blocks(text)
    if not blocks:
        return []
    items = []
    for index, block in enumerate(blocks):
        item = parse_listing_text(
            block,
            source_url=source_url if len(blocks) == 1 else extract_source_url(block) or source_url,
            title=title if len(blocks) == 1 else None,
        )
        if item["title"] or item["price_pln"] or item["area_m2"] or item["source_url"] or item["teryt"]:
            items.append(item)
        elif index == 0 and block:
            items.append(item)
    return items


def parse_listing_html(html: str, *, source_url: str | None = None) -> dict:
    structured = _from_json_ld(html) or {}
    og = _from_opengraph(html)
    plain = html_to_text(html)
    combined_parts = [
        structured.get("title") or og.get("title") or "",
        structured.get("description") or og.get("description") or "",
        plain,
    ]
    if structured.get("price_pln") is not None:
        combined_parts.append(f"{structured['price_pln']} zł")
    if structured.get("area_m2") is not None:
        combined_parts.append(f"{structured['area_m2']} m²")
    parsed = parse_listing_text(
        "\n".join(part for part in combined_parts if part),
        source_url=source_url or structured.get("source_url") or og.get("url"),
        title=structured.get("title") or og.get("title"),
    )
    if parsed["price_pln"] is None and structured.get("price_pln") is not None:
        parsed["price_pln"] = structured["price_pln"]
    if parsed["area_m2"] is None and structured.get("area_m2") is not None:
        parsed["area_m2"] = structured["area_m2"]
    if parsed["price_pln"] is not None and parsed["area_m2"]:
        parsed["price_per_m2"] = round(parsed["price_pln"] / parsed["area_m2"], 2)
    if not parsed["location_text"] and structured.get("location_text"):
        parsed["location_text"] = structured["location_text"]
    return parsed


def html_to_text(html: str) -> str:
    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", html or "")
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    text = re.sub(r"(?is)<noscript[^>]*>.*?</noscript>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p>", "\n", text)
    text = re.sub(r"(?i)</div>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    return re.sub(r"[ \t]+", " ", text).strip()


def validate_listing_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        raise ListingUrlError("Podaj adres ogłoszenia.")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise ListingUrlError("Dozwolone są tylko adresy http:// albo https://.")
    if parsed.username or parsed.password:
        raise ListingUrlError("Adres z loginem albo hasłem jest niedozwolony.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ListingUrlError("Adres nie ma nazwy hosta.")
    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES):
        raise ListingUrlError("Ten adres wskazuje na host lokalny albo wewnętrzny.")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if port not in {80, 443}:
        raise ListingUrlError("Dozwolone są tylko porty 80 i 443.")
    _assert_public_host(host, port)
    return raw


def fetch_listing_page(url: str, *, http: httpx.Client | None = None) -> dict:
    """Jednorazowe pobranie strony ogłoszenia. Bez ponawiania i bez crawlowania."""
    current = validate_listing_url(url)
    own_client = http is None
    client = http or httpx.Client(
        timeout=LISTING_FETCH_TIMEOUT,
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8"},
    )
    try:
        for _ in range(LISTING_MAX_REDIRECTS + 1):
            current = validate_listing_url(current)
            try:
                response = client.get(current)
            except httpx.TimeoutException as exc:
                raise ListingFetchError(
                    "Portal nie odpowiedział w krótkim czasie. Wklej treść ogłoszenia albo alertu."
                ) from exc
            except httpx.HTTPError as exc:
                raise ListingFetchError(
                    "Nie udało się pobrać strony ogłoszenia. Wklej treść ogłoszenia albo alertu."
                ) from exc
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                if not location:
                    raise ListingFetchError("Portal przekierował bez adresu docelowego.")
                current = urljoin(current, location)
                continue
            body = _read_limited(response)
            if _looks_blocked(response.status_code, body):
                raise ListingFetchError(
                    BLOCKED_FETCH_MESSAGE,
                    blocked=True,
                    status_code=response.status_code,
                )
            if response.status_code >= 400:
                raise ListingFetchError(
                    f"Portal zwrócił HTTP {response.status_code}. Wklej treść ogłoszenia albo alertu.",
                    status_code=response.status_code,
                )
            parsed = parse_listing_html(body, source_url=str(response.url) if response.url else current)
            parsed["fetched"] = True
            parsed["fetch_status"] = response.status_code
            return parsed
        raise ListingFetchError("Portal zbyt wiele razy przekierował zapytanie.")
    finally:
        if own_client:
            client.close()


def compare_listing_to_rcn(
    listing: dict,
    *,
    parcel_report: dict | None = None,
    location_rows: list[dict] | None = None,
    threshold_pct: float = OPPORTUNITY_DISCOUNT_PCT,
) -> dict:
    price = listing.get("price_pln")
    area = listing.get("area_m2")
    per_m2 = listing.get("price_per_m2")
    if per_m2 is None and price is not None and area:
        per_m2 = round(float(price) / float(area), 2)
    result = {
        "price_per_m2": per_m2,
        "rcn_median_per_m2": None,
        "discount_pct": None,
        "is_opportunity": False,
        "comparable": False,
        "rcn_scope": None,
        "rcn_sample_size": None,
        "rcn_note": None,
        "threshold_pct": threshold_pct,
        "sanity_ok": True,
    }
    if price is None or float(price) <= 0:
        result["rcn_note"] = "Brak ceny w ogłoszeniu, więc nie ma porównania z RCN."
        return result
    if area is None or float(area) <= 0:
        result["rcn_note"] = "Brak powierzchni w ogłoszeniu, więc zł/m² ani rabat nie są liczone."
        return result
    if per_m2 is not None and (float(per_m2) > MAX_PLAUSIBLE_PER_M2 or float(per_m2) < MIN_PLAUSIBLE_PER_M2):
        result["price_per_m2"] = None
        result["rcn_note"] = SANITY_NOTE
        result["sanity_ok"] = False
        return result
    result["sanity_ok"] = True

    teryt = (listing.get("teryt") or "").strip() or None
    if teryt:
        if not parcel_report:
            result["rcn_note"] = (
                "Tej działki nie ma jeszcze w bazie prześwietleń. "
                "Użyj „Prześwietl działkę i zapisz cenę ofertową”, żeby pobrać medianę RCN."
            )
            result["rcn_scope"] = "parcel"
            return result
        valuation = parcel_report.get("valuation") or {}
        ready = bool(valuation.get("ready"))
        median = valuation.get("median_per_m2") if ready else None
        comparison = compare_asking_price(
            float(price),
            area_m2=float(area),
            median_per_m2=None if median is None else float(median),
            valuation_ready=ready,
            threshold_pct=threshold_pct,
        )
        result["rcn_scope"] = "parcel"
        result["rcn_sample_size"] = valuation.get("n")
        if not comparison.get("comparable"):
            result["rcn_note"] = comparison.get("reason") or (
                "Porównanie z medianą RCN tej działki jest możliwe dopiero przy co najmniej "
                "3 porównywalnych transakcjach."
            )
            return result
        discount = comparison.get("discount_pct")
        if discount is not None and float(discount) < -95:
            result["price_per_m2"] = comparison.get("asking_per_m2") or per_m2
            result["rcn_note"] = SANITY_NOTE
            result["sanity_ok"] = False
            return result
        result.update(
            {
                "rcn_median_per_m2": comparison["rcn_median_per_m2"],
                "discount_pct": comparison["discount_pct"],
                "is_opportunity": bool(comparison.get("meets_threshold")),
                "comparable": True,
                "price_per_m2": comparison.get("asking_per_m2") or per_m2,
                "rcn_note": (
                    f"Porównanie z medianą RCN działki {teryt}: "
                    f"{comparison['rcn_median_per_m2']} zł/m²."
                ),
            }
        )
        return result

    rows = location_rows or []
    medians = [
        float(row["rcn_median_per_m2"])
        for row in rows
        if row.get("rcn_median_per_m2") is not None
    ]
    if not medians:
        result["rcn_note"] = NO_RCN_LOCATION
        result["rcn_scope"] = "location"
        return result
    median = quantile(medians, 0.5)
    if median is None or median <= 0:
        result["rcn_note"] = NO_RCN_LOCATION
        result["rcn_scope"] = "location"
        return result
    comparison = compare_asking_price(
        float(price),
        area_m2=float(area),
        median_per_m2=float(median),
        valuation_ready=True,
        threshold_pct=threshold_pct,
    )
    place = listing.get("gmina") or listing.get("powiat") or listing.get("location_text") or "tej lokalizacji"
    discount = comparison.get("discount_pct")
    if discount is not None and float(discount) < -95:
        result["rcn_scope"] = "location"
        result["price_per_m2"] = comparison.get("asking_per_m2") or per_m2
        result["rcn_note"] = SANITY_NOTE
        result["sanity_ok"] = False
        return result
    result.update(
        {
            "rcn_scope": "location",
            "rcn_sample_size": len(medians),
            "rcn_median_per_m2": comparison["rcn_median_per_m2"],
            "discount_pct": comparison["discount_pct"],
            "is_opportunity": bool(comparison.get("meets_threshold")),
            "comparable": bool(comparison.get("comparable")),
            "price_per_m2": comparison.get("asking_per_m2") or per_m2,
            "rcn_note": (
                f"Mediana z {len(medians)} zapisanych prześwietleń dla {place}: "
                f"{comparison['rcn_median_per_m2']} zł/m². To nie jest mediana konkretnej działki."
            ),
        }
    )
    return result


def apply_overrides(parsed: dict, overrides: dict) -> dict:
    item = dict(parsed)
    for key in ("title", "location_text", "teryt", "source_url", "gmina", "powiat", "miejscowosc"):
        value = overrides.get(key)
        if isinstance(value, str) and value.strip():
            item[key] = value.strip()
    if overrides.get("price_pln") is not None:
        item["price_pln"] = float(overrides["price_pln"])
    if overrides.get("area_m2") is not None:
        item["area_m2"] = float(overrides["area_m2"])
    if item.get("price_pln") is not None and item.get("area_m2"):
        item["price_per_m2"] = round(float(item["price_pln"]) / float(item["area_m2"]), 2)
    else:
        item["price_per_m2"] = None
    if item.get("location_text") and not item.get("gmina"):
        guessed = extract_location(item["location_text"])
        item["gmina"] = item.get("gmina") or guessed["gmina"]
        item["powiat"] = item.get("powiat") or guessed["powiat"]
        item["miejscowosc"] = item.get("miejscowosc") or guessed["miejscowosc"]
    return item


def seller_badge(seller_type: str | None) -> str:
    if seller_type == "prywatne":
        return "Prywatne"
    if seller_type == "biuro":
        return "Prawdopodobnie biuro"
    return "Do potwierdzenia"


def _assert_public_host(host: str, port: int) -> None:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if _blocked_ip(ip):
            raise ListingUrlError("Ten adres wskazuje na sieć prywatną albo lokalną.")
        return
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ListingUrlError("Nie udało się rozwiązać nazwy hosta tego adresu.") from exc
    if not infos:
        raise ListingUrlError("Nie udało się rozwiązać nazwy hosta tego adresu.")
    for info in infos:
        sockaddr = info[4]
        resolved = sockaddr[0]
        try:
            address = ipaddress.ip_address(resolved)
        except ValueError:
            raise ListingUrlError("Host zwrócił nieprawidłowy adres IP.")
        if _blocked_ip(address):
            raise ListingUrlError("Ten adres wskazuje na sieć prywatną albo lokalną.")


def _blocked_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if address.version == 6 and address.ipv4_mapped is not None:
        return _blocked_ip(address.ipv4_mapped)
    return bool(
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or address in ipaddress.ip_network("169.254.0.0/16")
        or address in ipaddress.ip_network("100.64.0.0/10")
    )


def _looks_blocked(status_code: int, body: str) -> bool:
    lowered = (body or "")[:4000].lower()
    if status_code in {401, 403, 429, 503}:
        return True
    if status_code == 200 and any(marker in lowered for marker in _CHALLENGE_MARKERS):
        if "ogłoszen" not in lowered and "dzialk" not in lowered and "działk" not in lowered:
            return True
    return False


def _read_limited(response: httpx.Response) -> str:
    content = response.content or b""
    if len(content) > LISTING_MAX_BYTES:
        content = content[:LISTING_MAX_BYTES]
    encoding = response.encoding or "utf-8"
    try:
        return content.decode(encoding, errors="replace")
    except LookupError:
        return content.decode("utf-8", errors="replace")


def _from_opengraph(html: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for match in re.finditer(
        r'<meta\b[^>]*(?:property|name)=["\']([^"\']+)["\'][^>]*content=["\']([^"\']*)["\'][^>]*>',
        html or "",
        flags=re.I,
    ):
        found[match.group(1).lower()] = unescape(match.group(2)).strip()
    for match in re.finditer(
        r'<meta\b[^>]*content=["\']([^"\']*)["\'][^>]*(?:property|name)=["\']([^"\']+)["\'][^>]*>',
        html or "",
        flags=re.I,
    ):
        found.setdefault(match.group(2).lower(), unescape(match.group(1)).strip())
    return {
        "title": found.get("og:title") or found.get("twitter:title"),
        "description": found.get("og:description") or found.get("description"),
        "url": found.get("og:url"),
        "price": found.get("product:price:amount") or found.get("og:price:amount"),
    }


def _from_json_ld(html: str) -> dict | None:
    for match in re.finditer(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html or "",
        flags=re.I | re.S,
    ):
        raw = match.group(1).strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        extracted = _walk_json_ld(payload)
        if extracted:
            return extracted
    return None


def _walk_json_ld(node: Any) -> dict | None:
    if isinstance(node, list):
        for item in node:
            found = _walk_json_ld(item)
            if found:
                return found
        return None
    if not isinstance(node, dict):
        return None
    types = node.get("@type")
    type_list = [types] if isinstance(types, str) else list(types or [])
    interesting = {item.lower() for item in type_list if isinstance(item, str)}
    offers = node.get("offers")
    price = None
    if isinstance(offers, dict):
        price = parse_polish_number(str(offers.get("price") or ""))
    elif isinstance(offers, list) and offers and isinstance(offers[0], dict):
        price = parse_polish_number(str(offers[0].get("price") or ""))
    if price is None and node.get("price") is not None:
        price = parse_polish_number(str(node.get("price")))
    area = None
    floor = node.get("floorSize") or node.get("area")
    if isinstance(floor, dict):
        area = parse_polish_number(str(floor.get("value") or ""))
        unit = str(floor.get("unitText") or floor.get("unitCode") or "").lower()
        if area is not None and unit in {"har", "ha", "hectare"}:
            area *= 10_000
    elif floor is not None:
        area = parse_polish_number(str(floor))
    address = node.get("address")
    location_text = None
    if isinstance(address, dict):
        location_text = ", ".join(
            str(address.get(key))
            for key in ("addressLocality", "addressRegion")
            if address.get(key)
        ) or None
    elif isinstance(address, str):
        location_text = address
    title = node.get("name") or node.get("headline")
    description = node.get("description")
    url = node.get("url")
    if interesting & {
        "product",
        "offer",
        "realestatelisting",
        "singlefamilyresidence",
        "place",
        "apartment",
    } or title or price or area:
        if title or price or area or description:
            return {
                "title": title,
                "description": description,
                "price_pln": price,
                "area_m2": area,
                "location_text": location_text,
                "source_url": url,
            }
    for value in node.values():
        found = _walk_json_ld(value)
        if found:
            return found
    return None


def _guess_title(text: str) -> str | None:
    for line in (text or "").splitlines():
        cleaned = re.sub(r"\s+", " ", line).strip(" -•\t")
        if len(cleaned) < 8:
            continue
        if URL_FIND_RE.fullmatch(cleaned):
            continue
        if extract_price_pln(cleaned) and len(cleaned) < 24:
            continue
        return cleaned[:180]
    compact = re.sub(r"\s+", " ", text or "").strip()
    return compact[:180] or None


def _first_group(pattern: re.Pattern, text: str) -> str | None:
    match = pattern.search(text or "")
    if not match:
        return None
    return match.group(1).strip()


def _clean_place(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = re.split(r"[,;/|]", value, maxsplit=1)[0]
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .:-")
    return cleaned[:80] or None


def _fold(value: str) -> str:
    table = str.maketrans("ąćęłńóśźż", "acelnoszz")
    return (value or "").lower().translate(table)


def _has_signal(folded_text: str, signal: str) -> bool:
    needle = re.escape(_fold(signal))
    return re.search(rf"(?<!\w){needle}(?!\w)", folded_text) is not None


def _unique_signals(signals: list[str]) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for signal in signals:
        key = _fold(signal)
        if key in seen:
            continue
        seen.add(key)
        unique.append(signal)
    return unique
