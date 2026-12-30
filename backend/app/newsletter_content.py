"""Budowa cotygodniowej treści newslettera z oficjalnych źródeł."""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime, timedelta, timezone
from html import unescape
from typing import Any
from urllib.parse import quote, urljoin
from zoneinfo import ZoneInfo

import httpx

from app.config import newsletter_llm_api_key, newsletter_llm_base_url, newsletter_llm_model
from app.newsletter_fetch import NewsletterFetchError, fetch_json, fetch_text
from app.plan_classify import event_type_label, plan_kind_label
from app.plan_store import list_events

log = logging.getLogger(__name__)

_WARSAW = ZoneInfo("Europe/Warsaw")
_FOLD = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")

LAW_KEYWORDS = (
    "prawo budowlane",
    "prawa budowlanego",
    "prawie budowlanym",
    "zagospodarowanie przestrzenne",
    "zagospodarowaniu przestrzenn",
    "zagospodarowania przestrzenn",
    "plan ogoln",
    "plan ogolny",
    "gruntow rolnych",
    "grunty rolne",
    "gruntow lesn",
    "grunty lesn",
    "podatek od nieruchom",
    "podatku od nieruchom",
    "geodez",
    "wycen",
    "rzeczoznawc",
    "ochrona gruntow rolnych",
    "ochronie gruntow rolnych",
    "kowr",
    "warunki zabudowy",
    "warunkow zabudowy",
    "warunkach zabudowy",
    "deweloper",
)

INVESTMENT_HINTS = (
    "inwestyc",
    "drog",
    "obwodnic",
    "przebudow",
    "rozbudow",
    "remont",
    "most",
    "wiadukt",
    "dk",
    "dw",
    "s7",
    "s8",
    "s17",
    "a2",
    "kolej",
    "transport",
    "infrastruktur",
    "dofinans",
    "fundusz",
    "gmin",
    "przestrzen",
    "plan ogol",
    "grunt",
    "dzialk",
    "meliorac",
)

SECTION_LAW = "prawo"
SECTION_DRAFTS = "projekty"
SECTION_INVEST = "inwestycje"
SECTION_PLANS = "plany"
SECTION_TENDERS = "przetargi"

SECTION_TITLES = {
    SECTION_LAW: "Zmiany w prawie",
    SECTION_DRAFTS: "Projekty przepisów",
    SECTION_INVEST: "Inwestycje drogowe i lokalne na Mazowszu",
    SECTION_PLANS: "Plany gmin",
    SECTION_TENDERS: "Okazje z przetargów",
}

ISAP_SEARCH = "https://api.sejm.gov.pl/eli/acts/search"
RCL_LIST = "https://legislacja.rcl.gov.pl/lista"
GDDKIA_NEWS = "https://www.gov.pl/web/gddkia-warszawa/aktualnosci"
MZDW_NEWS = "https://mzdw.pl/pl/aktualnosci"
MAZOVIA_NEWS = "https://mazovia.pl/pl/aktualnosci/"

_plans_impl = None
_tenders_impl = None
_llm_impl = None


def set_plans_impl(impl) -> None:
    global _plans_impl
    _plans_impl = impl


def set_tenders_impl(impl) -> None:
    global _tenders_impl
    _tenders_impl = impl


def set_llm_impl(impl) -> None:
    global _llm_impl
    _llm_impl = impl


def fold(value: str) -> str:
    return (value or "").translate(_FOLD).lower()


def matches_keywords(text: str, keywords: tuple[str, ...] = LAW_KEYWORDS) -> bool:
    hay = fold(text)
    return any(fold(word) in hay for word in keywords)


def week_bounds(now: datetime | None = None) -> tuple[datetime, datetime, str]:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    local = current.astimezone(_WARSAW)
    monday = (local - timedelta(days=local.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    start = monday - timedelta(days=7)
    iso = local.isocalendar()
    week_key = f"{iso.year}-W{iso.week:02d}"
    return start, local, week_key


def item_key(section: str, source_url: str, title: str) -> str:
    raw = f"{section}|{(source_url or '').strip().lower()}|{fold(title)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def first_sentence(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", unescape(text or "")).strip()
    if not cleaned:
        return ""
    match = re.split(r"(?<=[.!?])\s+", cleaned, maxsplit=1)
    sentence = match[0].strip()
    if len(sentence) > 280:
        sentence = sentence[:277].rstrip() + "…"
    return sentence


def template_summary(title: str, abstract: str | None = None) -> str:
    lead = first_sentence(abstract or "")
    title_clean = re.sub(r"\s+", " ", title or "").strip()
    if lead and fold(lead) != fold(title_clean):
        return lead
    if title_clean:
        return title_clean if title_clean.endswith(".") else title_clean + "."
    return "Szczegóły są w źródle."


def summarize_item(title: str, abstract: str | None = None) -> str:
    fallback = template_summary(title, abstract)
    writer = _llm_impl
    if writer is None and newsletter_llm_api_key():
        writer = _llm_summary
    if writer is None:
        return fallback
    try:
        written = writer(title, abstract or "", fallback)
    except Exception as exc:
        log.warning("Podsumowanie LLM nie powstało: %s", exc)
        return fallback
    text = re.sub(r"\s+", " ", str(written or "")).strip()
    if not text:
        return fallback
    if len(text) > 400:
        text = text[:397].rstrip() + "…"
    return text


def _llm_summary(title: str, abstract: str, fallback: str) -> str:
    prompt = (
        "Napisz 1-2 zdania po polsku, formą bezosobową, bez pierwszej osoby. "
        "Użyj wyłącznie faktów z tytułu i abstraktu. Nie dodawaj liczb, dat ani nazw, "
        "których nie ma w materiale. Jeśli brakuje treści, przepisz tytuł.\n\n"
        f"Tytuł: {title}\nAbstrakt: {abstract or title}\n"
    )
    url = newsletter_llm_base_url() + "/chat/completions"
    payload = {
        "model": newsletter_llm_model(),
        "temperature": 0,
        "messages": [
            {
                "role": "system",
                "content": "Jesteś redaktorem newslettera. Nie wymyślasz faktów.",
            },
            {"role": "user", "content": prompt},
        ],
    }
    with httpx.Client(timeout=20) as client:
        response = client.post(
            url,
            headers={
                "Authorization": f"Bearer {newsletter_llm_api_key()}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
    if response.status_code >= 400:
        raise RuntimeError(f"LLM HTTP {response.status_code}")
    body = response.json()
    choices = body.get("choices") or []
    if not choices:
        return fallback
    message = (choices[0] or {}).get("message") or {}
    return str(message.get("content") or fallback)


def build_issue_content(
    *,
    now: datetime | None = None,
    seen_keys: set[str] | None = None,
) -> dict[str, Any]:
    start, end, week_key = week_bounds(now)
    seen = set(seen_keys or ())
    sections = []
    builders = (
        (SECTION_LAW, lambda: collect_law_changes(start, end)),
        (SECTION_DRAFTS, lambda: collect_drafts(start, end)),
        (SECTION_INVEST, lambda: collect_investments(start, end)),
        (SECTION_PLANS, lambda: collect_plans(start, end)),
        (SECTION_TENDERS, lambda: collect_tenders()),
    )
    for section_id, builder in builders:
        try:
            items = builder()
        except Exception as exc:
            log.warning("Sekcja newslettera %s nie została zbudowana: %s", section_id, exc)
            items = []
        kept = []
        for item in items:
            key = item.get("item_key") or item_key(section_id, item.get("source_url") or "", item.get("title") or "")
            if key in seen:
                continue
            seen.add(key)
            item["item_key"] = key
            item["section"] = section_id
            if not item.get("summary"):
                item["summary"] = summarize_item(item.get("title") or "", item.get("abstract"))
            kept.append(item)
        if kept:
            sections.append(
                {
                    "id": section_id,
                    "title": SECTION_TITLES[section_id],
                    "items": kept,
                }
            )
    subject = f"Newsletter Ar — Radar gruntów ({week_key})"
    return {
        "week_key": week_key,
        "subject": subject,
        "generated_at": (now or datetime.now(timezone.utc)).isoformat(),
        "sections": sections,
    }


def collect_law_changes(start: datetime, end: datetime) -> list[dict[str, Any]]:
    date_from = start.date().isoformat()
    date_to = end.date().isoformat()
    found: dict[str, dict[str, Any]] = {}
    queries = (
        "prawo budowlane",
        "zagospodarowanie przestrzenne",
        "plan ogólny",
        "gruntów rolnych",
        "gruntów leśnych",
        "podatek od nieruchomości",
        "geodez",
        "wycen",
        "KOWR",
        "warunki zabudowy",
        "deweloper",
    )
    for title in queries:
        url = (
            f"{ISAP_SEARCH}?publisher=DU&title={quote(title)}"
            f"&pubDateFrom={date_from}&pubDateTo={date_to}&limit=20&sortBy=position&sortDir=desc"
        )
        try:
            payload = fetch_json(url)
        except (NewsletterFetchError, ValueError) as exc:
            log.warning("ISAP nie oddał wyników dla „%s”: %s", title, exc)
            continue
        items = payload.get("items") if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            continue
        for raw in items:
            if not isinstance(raw, dict):
                continue
            item_title = str(raw.get("title") or "").strip()
            if not item_title or not matches_keywords(item_title):
                continue
            year = raw.get("year")
            pos = raw.get("pos")
            eli = raw.get("ELI") or (f"DU/{year}/{pos}" if year and pos else "")
            source = f"https://isap.sejm.gov.pl/isap.nsf/DocDetails.xsp?id={raw.get('address') or ''}"
            if eli:
                source = f"https://api.sejm.gov.pl/eli/acts/{eli}"
            promulgation = raw.get("promulgation") or raw.get("announcementDate")
            key = str(raw.get("address") or eli or item_title)
            found[key] = {
                "title": item_title,
                "abstract": raw.get("displayAddress") or "",
                "item_date": _parse_date(promulgation),
                "source_url": source,
                "source_name": "Dziennik Ustaw / ELI",
                "summary": summarize_item(item_title, raw.get("displayAddress")),
            }
    return list(found.values())[:12]


def collect_drafts(start: datetime, end: datetime) -> list[dict[str, Any]]:
    try:
        html = fetch_text(RCL_LIST)
    except NewsletterFetchError as exc:
        log.warning("Lista projektów RCL jest niedostępna: %s", exc)
        return []
    items = parse_rcl_list(html)
    kept = []
    for item in items:
        blob = f"{item.get('title') or ''} {item.get('abstract') or ''}"
        if not matches_keywords(blob):
            continue
        stamp = item.get("item_date")
        if stamp and not _in_window(stamp, start, end, slack_days=10):
            continue
        item["summary"] = summarize_item(item["title"], item.get("abstract"))
        kept.append(item)
    return kept[:12]


def parse_rcl_list(html: str) -> list[dict[str, Any]]:
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html or "", flags=re.I | re.S)
    items = []
    for row in rows:
        cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, flags=re.I | re.S)
        if len(cells) < 3:
            continue
        title_html = cells[0]
        title = _strip_tags(title_html)
        if not title or fold(title) in {"tytul", "tytuł"}:
            continue
        href = _first_href(title_html)
        source = urljoin("https://legislacja.rcl.gov.pl/", href) if href else RCL_LIST
        created = _parse_pl_date(_strip_tags(cells[3]) if len(cells) > 3 else "")
        modified = _parse_pl_date(_strip_tags(cells[4]) if len(cells) > 4 else "")
        applicant = _strip_tags(cells[1]) if len(cells) > 1 else ""
        number = _strip_tags(cells[2]) if len(cells) > 2 else ""
        abstract = ", ".join(part for part in (applicant, number) if part)
        items.append(
            {
                "title": title,
                "abstract": abstract,
                "item_date": modified or created,
                "source_url": source,
                "source_name": "Rządowe Centrum Legislacji",
            }
        )
    return items


def collect_investments(start: datetime, end: datetime) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    sources = (
        (GDDKIA_NEWS, parse_gddkia, "GDDKiA Oddział Warszawa"),
        (MZDW_NEWS, parse_mzdw, "Mazowiecki Zarząd Dróg Wojewódzkich"),
        (MAZOVIA_NEWS, parse_mazovia, "Samorząd Województwa Mazowieckiego"),
    )
    for url, parser, source_name in sources:
        try:
            html = fetch_text(url)
        except NewsletterFetchError as exc:
            log.warning("%s nie oddał aktualności: %s", source_name, exc)
            continue
        for item in parser(html):
            item["source_name"] = source_name
            stamp = item.get("item_date")
            if stamp and not _in_window(stamp, start, end, slack_days=8):
                continue
            blob = f"{item.get('title') or ''} {item.get('abstract') or ''}"
            if source_name.startswith("Samorząd") and not _investment_like(blob):
                continue
            item["summary"] = summarize_item(item["title"], item.get("abstract"))
            items.append(item)
    return items[:15]


def parse_gddkia(html: str) -> list[dict[str, Any]]:
    blocks = re.findall(
        r'<span class="date">\s*([^<]+?)\s*</span>.*?'
        r'<div class="title">\s*<a href="([^"]+)">\s*([^<]+?)\s*</a>.*?'
        r'(?:<div class="intro">\s*(.*?)\s*</div>)?',
        html or "",
        flags=re.I | re.S,
    )
    items = []
    for date_raw, href, title, intro in blocks:
        items.append(
            {
                "title": _strip_tags(title),
                "abstract": _strip_tags(intro or ""),
                "item_date": _parse_pl_date(date_raw),
                "source_url": urljoin("https://www.gov.pl/", href),
            }
        )
    return items


def parse_mzdw(html: str) -> list[dict[str, Any]]:
    slugs = {
        fold(name): slug
        for name, slug in re.findall(r'name:"([^"]+)",slug:"([^"]+)"', html or "")
    }
    items = []
    seen = set()
    for match in re.finditer(
        r'<a href="(/pl/aktualnosci/[^"]+)"[^>]*>.*?<h4[^>]*>\s*([^<]+)\s*</h4>\s*<h3[^>]*>\s*(.*?)\s*</h3>',
        html or "",
        flags=re.I | re.S,
    ):
        href, date_raw, title = match.group(1), match.group(2), _strip_tags(match.group(3))
        if not title or title in seen:
            continue
        seen.add(title)
        items.append(
            {
                "title": title,
                "abstract": "",
                "item_date": _parse_pl_date(date_raw),
                "source_url": urljoin("https://mzdw.pl/", href),
            }
        )
    for match in re.finditer(
        r"<h4[^>]*>\s*(\d{2}\.\d{2}\.\d{4})\s*</h4>\s*<h3[^>]*>\s*(.*?)\s*</h3>\s*(?:<p[^>]*>\s*(.*?)\s*</p>)?",
        html or "",
        flags=re.I | re.S,
    ):
        date_raw, title, abstract = match.group(1), _strip_tags(match.group(2)), _strip_tags(match.group(3) or "")
        if not title or title in seen:
            continue
        seen.add(title)
        slug = slugs.get(fold(title))
        source = f"https://mzdw.pl/pl/aktualnosci/{slug}" if slug else MZDW_NEWS
        items.append(
            {
                "title": title,
                "abstract": abstract,
                "item_date": _parse_pl_date(date_raw),
                "source_url": source,
            }
        )
    return items


def parse_mazovia(html: str) -> list[dict[str, Any]]:
    items = []
    seen = set()
    for match in re.finditer(
        r'<a href="([^"]*aktualnosci/[^"]+)">\s*([^<]+?)\s*</a>\s*</[^>]+>\s*<div class="news-lead">(.*?)</div>',
        html or "",
        flags=re.I | re.S,
    ):
        href, title, lead = match.group(1), _strip_tags(match.group(2)), _strip_tags(match.group(3))
        if not title or title in seen:
            continue
        seen.add(title)
        items.append(
            {
                "title": title,
                "abstract": lead,
                "item_date": None,
                "source_url": urljoin("https://mazovia.pl/", href),
            }
        )
    if items:
        return items
    for match in re.finditer(
        r'<a href="([^"]+)">\s*([^<]{12,180})\s*</a>',
        html or "",
        flags=re.I,
    ):
        href, title = match.group(1), _strip_tags(match.group(2))
        if "aktualnosci" not in href or title in seen:
            continue
        seen.add(title)
        items.append(
            {
                "title": title,
                "abstract": "",
                "item_date": None,
                "source_url": urljoin("https://mazovia.pl/", href),
            }
        )
    return items


def collect_plans(start: datetime, end: datetime) -> list[dict[str, Any]]:
    loader = _plans_impl or _load_plan_events
    events = loader()
    items = []
    for event in events or []:
        if event.get("baseline"):
            continue
        teryt = str(event.get("gmina_teryt") or "")
        if not teryt.startswith("14"):
            continue
        stamp = _event_datetime(event)
        if stamp and not (start - timedelta(days=1) <= stamp <= end + timedelta(days=1)):
            continue
        title = str(event.get("title") or "").strip()
        if not title:
            continue
        kind = plan_kind_label(event.get("plan_kind"))
        stage = event_type_label(event.get("event_type"))
        commune = event.get("commune") or ""
        abstract = ", ".join(part for part in (commune, kind, stage) if part)
        source = event.get("source_url") or "https://radargruntow.pl/"
        items.append(
            {
                "title": title,
                "abstract": abstract,
                "item_date": stamp.date() if stamp else None,
                "source_url": source,
                "source_name": event.get("source_name") or "Rejestr planów",
                "summary": summarize_item(title, abstract),
            }
        )
    return items[:12]


def collect_tenders() -> list[dict[str, Any]]:
    loader = _tenders_impl or _load_tender_opportunities
    rows = loader() or []
    okazje = [item for item in rows if item.get("is_opportunity") is True]
    okazje.sort(key=lambda item: float(item.get("discount_pct") or 0), reverse=True)
    items = []
    for raw in okazje[:5]:
        title = str(raw.get("title") or "Ogłoszenie sprzedaży gruntu").strip()
        bits = []
        if raw.get("gmina"):
            bits.append(str(raw["gmina"]))
        if raw.get("price_total") is not None:
            bits.append(f"cena wywoławcza {raw['price_total']} zł")
        if raw.get("area_m2") is not None:
            bits.append(f"powierzchnia {raw['area_m2']} m²")
        if raw.get("discount_pct") is not None:
            bits.append(f"rabat względem mediany RCN {raw['discount_pct']}%")
        abstract = ". ".join(bits)
        source = raw.get("url") or raw.get("source_url") or ""
        items.append(
            {
                "title": title,
                "abstract": abstract,
                "item_date": _parse_date(raw.get("deadline") or raw.get("published_at")),
                "source_url": source,
                "source_name": raw.get("source_name") or raw.get("source") or "Przetarg",
                "summary": summarize_item(title, abstract),
            }
        )
    return items[:5] if len(items) >= 3 or items else items


def _load_plan_events() -> list[dict[str, Any]]:
    try:
        return list_events(limit=200)
    except Exception as exc:
        log.warning("Zdarzenia planów nie zostały odczytane: %s", exc)
        return []


def _load_tender_opportunities() -> list[dict[str, Any]]:
    try:
        from app.tenders import tender_status

        payload = tender_status(only_opportunities=True)
        return list(payload.get("items") or [])
    except Exception as exc:
        log.warning("Lista okazji z przetargów nie została odczytana: %s", exc)
        return []


def _investment_like(text: str) -> bool:
    hay = fold(text)
    return any(hint in hay for hint in INVESTMENT_HINTS)


def _in_window(stamp: date, start: datetime, end: datetime, slack_days: int = 7) -> bool:
    begin = (start - timedelta(days=slack_days)).date()
    finish = (end + timedelta(days=1)).date()
    return begin <= stamp <= finish


def _event_datetime(event: dict) -> datetime | None:
    for key in ("published_at", "detected_at"):
        value = event.get(key)
        if not value:
            continue
        if isinstance(value, datetime):
            stamp = value
        else:
            try:
                stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except ValueError:
                continue
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp
    return None


def _parse_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    parsed = _parse_pl_date(text)
    if parsed:
        return parsed
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_pl_date(value: str) -> date | None:
    text = (value or "").strip()
    match = re.search(r"(\d{2})[.\-](\d{2})[.\-](\d{4})", text)
    if match:
        day, month, year = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
        try:
            return date(year, month, day)
        except ValueError:
            return None
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def _strip_tags(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", unescape(text)).strip()


def _first_href(value: str) -> str:
    match = re.search(r'href="([^"]+)"', value or "", flags=re.I)
    return match.group(1) if match else ""
