"""Wykrywanie nowych i zmienionych zbiorów POG/MPZP oraz ogłoszeń BIP.

Pierwszy udany odczyt źródła jest linią bazową: zdarzenia trafiają na oś czasu,
ale nie uruchamiają alertu. Późniejsza zmiana fingerprintu albo nowe ogłoszenie
tworzy zdarzenie. Błąd pobrania nie kasuje poprzedniego stanu.
"""

from __future__ import annotations

import json
import logging
import re
from html.parser import HTMLParser
from urllib.parse import urljoin
from xml.etree import ElementTree as ET

from app.eziudp import parse_eziudp_payload
from app.plan_catalog import bip_sources_for_gmina, extra_gmina_stub
from app.plan_classify import classify_announcement, fold
from app.plan_fetch import PlanFetchError, fetch_text, fingerprint_text
from app.plan_store import get_snapshot, insert_event, save_snapshot_failure, save_snapshot_success
from app.tenders import parse_spa_articles

log = logging.getLogger(__name__)

EZIUDP_API = "https://integracja.gugik.gov.pl/eziudp/api.php"
ATOM_MPZP = "https://mpzp.igeomap.pl/atom"
ATOM_POG = "https://mpzp.igeomap.pl/atom/pog/{teryt}/"
REJESTR_POG_WFS = "https://rejestr-urbanistyczny.gov.pl/uslugi-sieciowe/app-pog/wfs"
REJESTR_MPZP_WFS = "https://rejestr-urbanistyczny.gov.pl/uslugi-sieciowe/app-mpzp/wfs"

STATUS_TO_EVENT = {
    "elaboration": "przystapienie",
    "consultation": "konsultacje",
    "adoption": "uchwalenie",
    "legalforce": "uchwalenie",
}


def scan_gmina(gmina: dict) -> dict:
    """Skanuje jedną gminę. Zwraca nowe zdarzenia i listę błędów źródeł."""
    teryt = gmina["teryt"]
    created = []
    errors = []
    for scanner in (
        _scan_eziudp,
        _scan_atom_mpzp,
        _scan_atom_pog,
        _scan_rejestr_pog,
        _scan_rejestr_mpzp,
        _scan_bip,
    ):
        try:
            created.extend(scanner(gmina) or [])
        except PlanFetchError as exc:
            errors.append(str(exc))
            log.info("Źródło planu dla %s: %s", teryt, exc)
        except Exception as exc:
            errors.append(str(exc))
            log.info("Skan planu dla %s nie powiódł się: %s", teryt, exc)
    return {"gmina_teryt": teryt, "events": created, "errors": errors}


def _scan_eziudp(gmina: dict) -> list[dict]:
    teryt = gmina["teryt"]
    url = f"{EZIUDP_API}?teryt={teryt}&format=json"
    key = f"eziudp:{teryt}"
    try:
        text = fetch_text(url, accept="application/json,text/csv,text/html,*/*")
    except PlanFetchError as exc:
        save_snapshot_failure(key, str(exc))
        raise
    parsed = parse_eziudp_payload(text, gmina_teryt=teryt)
    payload = {
        "pog": parsed.get("pog"),
        "mpzp": parsed.get("mpzp"),
        "sui_kzp": parsed.get("sui_kzp"),
        "rows": parsed.get("rows"),
    }
    fingerprint = fingerprint_text(json.dumps(payload, sort_keys=True, ensure_ascii=False))
    return _commit_spatial(
        gmina,
        key,
        fingerprint,
        payload,
        source_url=url,
        source_name="EZiUDP GUGiK",
        title_new="W EZiUDP pojawił się zbiór planu",
        title_changed="W EZiUDP zmienił się zbiór albo usługa planu",
        plan_kind=_kind_from_eziudp(payload),
    )


def _scan_atom_mpzp(gmina: dict) -> list[dict]:
    teryt = gmina["teryt"]
    url = f"{ATOM_MPZP}?gmina={teryt}&typ=1"
    try:
        text = fetch_text(url, accept="application/atom+xml,application/xml,text/xml,*/*")
    except PlanFetchError as exc:
        save_snapshot_failure(f"atom-mpzp:{teryt}", str(exc))
        raise
    payload = _parse_atom(text)
    fingerprint = fingerprint_text(json.dumps(payload, sort_keys=True, ensure_ascii=False))
    return _commit_spatial(
        gmina,
        f"atom-mpzp:{teryt}",
        fingerprint,
        payload,
        source_url=url,
        source_name="ATOM MPZP",
        title_new="W usłudze ATOM pojawił się zbiór MPZP",
        title_changed="Zbiór MPZP w usłudze ATOM został zaktualizowany",
        plan_kind="mpzp",
    )


def _scan_atom_pog(gmina: dict) -> list[dict]:
    teryt = gmina["teryt"]
    url = ATOM_POG.format(teryt=teryt)
    try:
        text = fetch_text(url, accept="application/atom+xml,application/xml,text/xml,*/*")
    except PlanFetchError as exc:
        save_snapshot_failure(f"atom-pog:{teryt}", str(exc))
        raise
    payload = _parse_atom(text)
    fingerprint = fingerprint_text(json.dumps(payload, sort_keys=True, ensure_ascii=False))
    return _commit_spatial(
        gmina,
        f"atom-pog:{teryt}",
        fingerprint,
        payload,
        source_url=url,
        source_name="ATOM POG",
        title_new="W usłudze ATOM pojawił się zbiór planu ogólnego",
        title_changed="Zbiór planu ogólnego w usłudze ATOM został zaktualizowany",
        plan_kind="pog",
    )


def _scan_rejestr_pog(gmina: dict) -> list[dict]:
    return _scan_rejestr(gmina, kind="pog")


def _scan_rejestr_mpzp(gmina: dict) -> list[dict]:
    return _scan_rejestr(gmina, kind="mpzp")


def _scan_rejestr(gmina: dict, *, kind: str) -> list[dict]:
    bbox = gmina.get("bbox")
    if not bbox:
        return []
    teryt = gmina["teryt"]
    if kind == "pog":
        base = REJESTR_POG_WFS
        typename = "app-pog:AktPlanowaniaPrzestrzennego"
    else:
        base = REJESTR_MPZP_WFS
        typename = "app-mpzp:AktPlanowaniaPrzestrzennego"
    miny, minx, maxy, maxx = bbox[0], bbox[1], bbox[2], bbox[3]
    acts = []
    try:
        # Rejestr odrzuca COUNT większe niż kilka obiektów (HTTP 400).
        for start in range(0, 40, 5):
            url = (
                f"{base}?SERVICE=WFS&VERSION=2.0.0&REQUEST=GetFeature"
                f"&TYPENAMES={typename}&COUNT=5&STARTINDEX={start}"
                f"&BBOX={miny},{minx},{maxy},{maxx},urn:ogc:def:crs:EPSG::4326"
            )
            try:
                text = fetch_text(url, accept="application/gml+xml,text/xml,*/*", timeout=45)
            except PlanFetchError:
                if start == 0:
                    raise
                break
            page = parse_app_acts(text)
            acts.extend(item for item in page if teryt in (item.get("id") or ""))
            if len(page) < 5:
                break
    except PlanFetchError as exc:
        save_snapshot_failure(f"rejestr-{kind}:{teryt}", str(exc))
        raise
    # Unikalne akty, gdy kolejne strony nachodzą na siebie.
    uniq = {}
    for item in acts:
        uniq[item.get("id") or item.get("title")] = item
    acts = list(uniq.values())
    payload = {"acts": acts, "count": len(acts)}
    fingerprint = fingerprint_text(json.dumps(payload, sort_keys=True, ensure_ascii=False))
    key = f"rejestr-{kind}:{teryt}"
    previous = get_snapshot(key)
    baseline = previous is None
    save_snapshot_success(key, fingerprint, payload)
    created = []
    previous_ids = {}
    if previous and isinstance(previous.get("payload"), dict):
        for item in previous["payload"].get("acts") or []:
            previous_ids[item.get("id")] = item
    for act in acts:
        event_type = STATUS_TO_EVENT.get(fold(act.get("status") or ""), None)
        if previous is None:
            event_type = event_type or "dataset_new"
        elif act.get("id") not in previous_ids:
            event_type = event_type or "dataset_new"
        elif (previous_ids[act.get("id")] or {}).get("wersja") != act.get("wersja"):
            event_type = "dataset_changed"
        else:
            continue
        event = insert_event(
            {
                "event_key": f"{key}:{act.get('id')}:{act.get('wersja')}:{event_type}",
                "gmina_teryt": teryt,
                "commune": gmina.get("name"),
                "county": gmina.get("county"),
                "plan_kind": kind,
                "event_type": event_type,
                "title": act.get("title") or f"Akt {kind.upper()} w Rejestrze Urbanistycznym",
                "source_url": "https://rejestr-urbanistyczny.gov.pl/",
                "source_name": "Rejestr Urbanistyczny",
                "deadline": None,
                "baseline": baseline,
                "payload": act,
            }
        )
        if event:
            created.append(event)
    if previous and previous.get("fingerprint") != fingerprint and not created:
        event = insert_event(
            {
                "event_key": f"{key}:{fingerprint[:16]}:dataset_changed",
                "gmina_teryt": teryt,
                "commune": gmina.get("name"),
                "county": gmina.get("county"),
                "plan_kind": kind,
                "event_type": "dataset_changed",
                "title": f"Zmiana zbioru {kind.upper()} w Rejestrze Urbanistycznym",
                "source_url": "https://rejestr-urbanistyczny.gov.pl/",
                "source_name": "Rejestr Urbanistyczny",
                "baseline": False,
                "payload": payload,
            }
        )
        if event:
            created.append(event)
    return created


def _scan_bip(gmina: dict) -> list[dict]:
    created = []
    errors = []
    sources = bip_sources_for_gmina(gmina["teryt"])
    if not sources:
        return []
    ok_sources = 0
    for source in sources:
        key = f"bip:{source['id']}"
        try:
            items = _read_bip_source(source)
        except PlanFetchError as exc:
            save_snapshot_failure(key, str(exc))
            errors.append(str(exc))
            continue
        ok_sources += 1
        fingerprint = fingerprint_text(json.dumps(items, sort_keys=True, ensure_ascii=False))
        previous = get_snapshot(key)
        baseline = previous is None
        save_snapshot_success(key, fingerprint, {"items": items})
        seen = set()
        if previous and isinstance(previous.get("payload"), dict):
            for item in previous["payload"].get("items") or []:
                seen.add(item.get("url") or item.get("title"))
        for item in items:
            marker = item.get("url") or item.get("title")
            if previous is not None and marker in seen:
                continue
            classified = classify_announcement(item.get("title"), item.get("body"))
            if not classified:
                continue
            event = insert_event(
                {
                    "event_key": f"{key}:{fingerprint_text(marker or classified['title'])[:20]}:{classified['event_type']}",
                    "gmina_teryt": gmina["teryt"],
                    "commune": gmina.get("name"),
                    "county": gmina.get("county"),
                    "plan_kind": classified["plan_kind"],
                    "event_type": classified["event_type"],
                    "title": classified["title"],
                    "source_url": item.get("url") or source["url"],
                    "source_name": source["name"],
                    "deadline": classified.get("deadline"),
                    "baseline": baseline,
                    "payload": item,
                }
            )
            if event:
                created.append(event)
    if errors and ok_sources == 0:
        raise PlanFetchError("; ".join(errors[:3]))
    return created


def _commit_spatial(
    gmina: dict,
    key: str,
    fingerprint: str,
    payload: dict,
    *,
    source_url: str,
    source_name: str,
    title_new: str,
    title_changed: str,
    plan_kind: str,
) -> list[dict]:
    previous = get_snapshot(key)
    if previous is None:
        save_snapshot_success(key, fingerprint, payload)
        event = insert_event(
            {
                "event_key": f"{key}:{fingerprint[:16]}:dataset_new",
                "gmina_teryt": gmina["teryt"],
                "commune": gmina.get("name"),
                "county": gmina.get("county"),
                "plan_kind": plan_kind,
                "event_type": "dataset_new",
                "title": title_new,
                "source_url": source_url,
                "source_name": source_name,
                "baseline": True,
                "payload": payload,
            }
        )
        return [event] if event else []
    if previous.get("fingerprint") == fingerprint:
        save_snapshot_success(key, fingerprint, payload)
        return []
    save_snapshot_success(key, fingerprint, payload)
    event = insert_event(
        {
            "event_key": f"{key}:{fingerprint[:16]}:dataset_changed",
            "gmina_teryt": gmina["teryt"],
            "commune": gmina.get("name"),
            "county": gmina.get("county"),
            "plan_kind": plan_kind,
            "event_type": "dataset_changed",
            "title": title_changed,
            "source_url": source_url,
            "source_name": source_name,
            "baseline": False,
            "payload": payload,
        }
    )
    return [event] if event else []


def _read_bip_source(source: dict) -> list[dict]:
    url = source["url"]
    platform = source.get("platform") or "html"
    if platform == "rss":
        payload = fetch_text(url, accept="application/rss+xml,application/xml,text/xml,*/*")
        return _parse_rss_items(payload, page_url=url)
    if platform == "spa" and source.get("menu_id"):
        api = urljoin(url, f"/api/menu/{source['menu_id']}/articles?limit=40&offset=0")
        payload = fetch_text(api, accept="application/json,*/*")
        parsed = parse_spa_articles(payload, page_url=url, source=source)
        items = []
        for item in parsed:
            items.append({"title": item.get("title"), "url": item.get("url"), "body": item.get("title")})
        # SPA parser przetargów odrzuca tytuły bez sprzedaży. Czytamy też surowe artykuły.
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise PlanFetchError("BIP SPA zwrócił nieczytelny JSON.") from exc
        origin = urljoin(url, "/")
        for article in data.get("articles") or []:
            title = article.get("title") or article.get("name") or ""
            link = article.get("link") or ""
            items.append({"title": title, "url": urljoin(origin, link) if link else url, "body": title})
        return _dedupe_items(items)
    html = fetch_text(url)
    return _parse_html_items(html, page_url=url)


def _parse_rss_items(payload: str, *, page_url: str) -> list[dict]:
    items = []
    blocks = re.findall(r"<item\b[^>]*>(.*?)</item>", payload or "", re.I | re.S)
    if not blocks:
        blocks = re.findall(r"<entry\b[^>]*>(.*?)</entry>", payload or "", re.I | re.S)
    if not blocks and "<rss" not in (payload or "").lower() and "<feed" not in (payload or "").lower():
        raise PlanFetchError("Kanał RSS nie zawiera pozycji.")
    for block in blocks:
        title = _xml_text(block, "title")
        link = _xml_text(block, "link") or _xml_attr(block, "link", "href")
        description = _xml_text(block, "description") or _xml_text(block, "summary") or _xml_text(block, "content")
        items.append(
            {
                "title": title,
                "url": urljoin(page_url, link or page_url),
                "body": description,
            }
        )
    return items


def _parse_html_items(page_html: str, *, page_url: str) -> list[dict]:
    items = []
    for href, raw in re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page_html or "", re.I | re.S):
        title = re.sub(r"<[^>]+>", " ", raw)
        title = re.sub(r"\s+", " ", title).strip()
        if len(title) < 12:
            continue
        items.append({"title": title, "url": urljoin(page_url, href), "body": title})
    for match in re.finditer(r"<h[1-3]\b[^>]*>(.*?)</h[1-3]>", page_html or "", re.I | re.S):
        title = re.sub(r"<[^>]+>", " ", match.group(1))
        title = re.sub(r"\s+", " ", title).strip()
        if len(title) >= 12:
            items.append({"title": title, "url": page_url, "body": title})
    if not items and len(page_html or "") < 40:
        raise PlanFetchError("Strona BIP nie zawiera listy ogłoszeń.")
    return _dedupe_items(items)


def parse_app_acts(xml: str) -> list[dict]:
    if not xml or ("Exception" in xml[:500] and "member" not in xml):
        raise PlanFetchError("WFS Rejestru Urbanistycznego zwrócił błąd.")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise PlanFetchError(f"Nieczytelny GML Rejestru: {exc}") from exc
    acts = []
    for member in root.iter():
        if _local(member.tag) not in {"member", "featureMember"}:
            continue
        children = list(member)
        if not children:
            continue
        node = children[0]
        ident = node.attrib.get("{http://www.opengis.net/gml/3.2}id") or node.attrib.get("id")
        title = _child_text(node, "tytul")
        wersja = _child_text(node, "wersjaId")
        status = None
        for child in node.iter():
            if _local(child.tag) == "status":
                href = child.attrib.get("{http://www.w3.org/1999/xlink}href") or child.attrib.get("href") or ""
                status = href.rsplit("/", 1)[-1] or (child.attrib.get("title") or "")
                break
        acts.append({"id": ident, "title": title, "wersja": wersja, "status": status})
    return acts


def _parse_atom(text: str) -> dict:
    updated = re.findall(r"<updated>([^<]+)</updated>", text or "", re.I)
    titles = re.findall(r"<title[^>]*>([^<]+)</title>", text or "", re.I)
    links = re.findall(r'<link[^>]+href="([^"]+)"', text or "", re.I)
    if not updated and not titles and "feed" not in (text or "").lower() and "atom" not in (text or "").lower():
        raise PlanFetchError("Usługa ATOM nie zwróciła kanału.")
    return {
        "updated": updated[:8],
        "titles": [item.strip() for item in titles[:8]],
        "links": links[:8],
    }


def _kind_from_eziudp(payload: dict) -> str:
    pog = payload.get("pog") or {}
    mpzp = payload.get("mpzp") or {}
    if pog.get("available") or pog.get("name"):
        if mpzp.get("available") or mpzp.get("name"):
            return "pog"
        return "pog"
    if mpzp.get("available") or mpzp.get("name"):
        return "mpzp"
    return "mpzp"


def _dedupe_items(items: list[dict]) -> list[dict]:
    seen = set()
    result = []
    for item in items:
        key = (item.get("url") or "") + "|" + (item.get("title") or "")
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _xml_text(block: str, tag: str) -> str:
    match = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", block or "", re.I | re.S)
    if not match:
        return ""
    text = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", match.group(1), flags=re.S)
    return re.sub(r"<[^>]+>", " ", text).strip()


def _xml_attr(block: str, tag: str, attr: str) -> str:
    match = re.search(rf"<{tag}\b[^>]*{attr}=\"([^\"]+)\"", block or "", re.I)
    return match.group(1) if match else ""


def _child_text(node, local_name: str) -> str | None:
    for child in node.iter():
        if _local(child.tag) == local_name and (child.text or "").strip():
            return child.text.strip()
    return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


# HTMLParser kept available for future BIP layouts; current parser uses regex anchors.
_ = HTMLParser
_ = extra_gmina_stub
