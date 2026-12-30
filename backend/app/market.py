"""Automatyczny skan ogłoszeń działek, ocena względem RCN i lista dla abonenta.

Nowe pozycje są oceniane tą samą logiką co ogłoszenia wklejone ręcznie:
cena, powierzchnia, TERYT gdy da się go ustalić, mediana RCN i strażnik
nierealnej stawki. Duplikaty z kilku źródeł albo ponownej publikacji
schodzą do jednej pozycji kanonicznej.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import datetime, timezone

from app.listings import SANITY_NOTE, compare_listing_to_rcn, extract_teryt
from app.market_scan import fetch_enabled_listings
from app.market_sources import public_source_catalog
from app.valuation import OPPORTUNITY_DISCOUNT_PCT, meets_discount_threshold

log = logging.getLogger(__name__)

SCAN_HOURS = float(os.environ.get("MARKET_SCAN_HOURS", "3"))
_lock = threading.Lock()
_scanning = False
_last_report: dict | None = None
_teryt_lookup_impl = None  # test hook


def start_market_scan() -> None:
    if os.environ.get("MARKET_SCAN_BACKGROUND", "1") == "0":
        return
    thread = threading.Thread(target=_background_loop, name="market-scan", daemon=True)
    thread.start()


def scan_market(*, wait: bool = True) -> dict:
    global _scanning, _last_report
    with _lock:
        if _scanning and _last_report is not None:
            return _last_report
        _scanning = True
    try:
        report = _run_scan()
        with _lock:
            _last_report = report
        return report
    finally:
        with _lock:
            _scanning = False


def last_scan_report() -> dict | None:
    with _lock:
        return _last_report


def evaluate_market_item(item: dict, *, threshold_pct: float = OPPORTUNITY_DISCOUNT_PCT) -> dict:
    from app.db import get_parcel, parcels_with_rcn_for_location

    evaluated = dict(item)
    teryt = (evaluated.get("teryt") or extract_teryt(evaluated.get("title") or "") or "").strip() or None
    if not teryt:
        teryt = _resolve_teryt(evaluated)
    evaluated["teryt"] = teryt
    parcel_report = None
    if teryt:
        try:
            parcel_report = get_parcel(teryt)
        except Exception:
            parcel_report = None
    location_rows = []
    if not parcel_report:
        try:
            location_rows = parcels_with_rcn_for_location(
                gmina=evaluated.get("gmina"),
                powiat=evaluated.get("powiat"),
                location_text=evaluated.get("location_text"),
            )
        except Exception:
            location_rows = []
        if not teryt:
            evaluated["teryt"] = None
    listing = {
        "price_pln": evaluated.get("price_pln"),
        "area_m2": evaluated.get("area_m2"),
        "price_per_m2": evaluated.get("price_per_m2"),
        "teryt": teryt if parcel_report else None,
        "gmina": evaluated.get("gmina"),
        "powiat": evaluated.get("powiat"),
        "location_text": evaluated.get("location_text"),
    }
    comparison = compare_listing_to_rcn(
        listing,
        parcel_report=parcel_report,
        location_rows=location_rows,
        threshold_pct=threshold_pct,
    )
    evaluated.update(comparison)
    if evaluated.get("sanity_ok") is False or evaluated.get("rcn_note") == SANITY_NOTE:
        evaluated["sanity_ok"] = False
        evaluated["comparable"] = False
        evaluated["is_opportunity"] = False
        evaluated["discount_pct"] = None
        evaluated["rcn_note"] = SANITY_NOTE
    else:
        evaluated["sanity_ok"] = True
    evaluated["parcel_in_db"] = bool(parcel_report)
    return evaluated


def listing_matches_watch(item: dict, watch: dict, subscriber: dict) -> bool:
    areas = watch.get("areas") or []
    if not areas and subscriber.get("area_label"):
        areas = [subscriber["area_label"]]
    if areas and not any(_area_matches(label, item) for label in areas):
        return False
    price = item.get("price_pln")
    area = item.get("area_m2")
    if watch.get("min_price_pln") is not None and (price is None or float(price) < float(watch["min_price_pln"])):
        return False
    if watch.get("max_price_pln") is not None and (price is None or float(price) > float(watch["max_price_pln"])):
        return False
    if watch.get("min_area_m2") is not None and (area is None or float(area) < float(watch["min_area_m2"])):
        return False
    if watch.get("max_area_m2") is not None and (area is None or float(area) > float(watch["max_area_m2"])):
        return False
    return True


def apply_user_threshold(item: dict, threshold_pct: float) -> dict:
    view = dict(item)
    discount = view.get("discount_pct")
    view["opportunity_threshold_pct"] = threshold_pct
    if discount is None or not view.get("comparable"):
        view["is_opportunity"] = False
    else:
        view["is_opportunity"] = meets_discount_threshold(discount, threshold_pct)
    return view


def default_watch(subscriber: dict) -> dict:
    area = (subscriber.get("area_label") or subscriber.get("area") or "").strip()
    return {
        "auto_alerts": True,
        "tender_alerts": True,
        "areas": [area] if area else [],
        "min_price_pln": None,
        "max_price_pln": None,
        "min_area_m2": None,
        "max_area_m2": None,
    }


def market_status_payload() -> dict:
    report = last_scan_report() or {}
    return {
        "sources": public_source_catalog(),
        "last_scan": report or None,
        "scan_hours": SCAN_HOURS,
    }


def _run_scan() -> dict:
    from app.db import get_market_listing, upsert_market_listing
    from app.market_notify import notify_new_market_listings

    started = datetime.now(timezone.utc)
    raw_items, source_report = fetch_enabled_listings()
    saved = []
    new_canonical = []
    for raw in raw_items:
        evaluated = evaluate_market_item(raw)
        stored = upsert_market_listing(evaluated)
        saved.append(stored)
        if stored.get("inserted"):
            new_canonical.append(stored)
    from app.db import rebuild_market_canonical

    rebuild_market_canonical()
    refreshed = []
    for item in new_canonical:
        current = get_market_listing(item["id"])
        if current and current.get("is_canonical"):
            refreshed.append(current)
    new_canonical = refreshed
    alerts = 0
    try:
        alerts = notify_new_market_listings(new_canonical)
    except Exception as exc:
        log.warning("Alerty ogłoszeń z rynku nie wyszły: %s", exc)
    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    return {
        "scanned_at": started.isoformat(),
        "elapsed_seconds": round(elapsed, 2),
        "fetched": len(raw_items),
        "saved": len(saved),
        "new_canonical": len(new_canonical),
        "alerts_sent": alerts,
        "sources": source_report,
    }


def _background_loop() -> None:
    try:
        scan_market(wait=True)
    except Exception as exc:
        log.warning("Pierwszy skan ogłoszeń z rynku nie doszedł do skutku: %s", exc)
    while True:
        time.sleep(max(SCAN_HOURS, 0.25) * 3600)
        try:
            scan_market(wait=True)
        except Exception as exc:
            log.warning("Skan ogłoszeń z rynku nie doszedł do skutku: %s", exc)


def _resolve_teryt(item: dict) -> str | None:
    title = item.get("title") or ""
    number = _parcel_number(title)
    gmina = item.get("gmina")
    if not number or not gmina:
        return None
    if _teryt_lookup_impl is not None:
        return _teryt_lookup_impl(gmina, None, number)
    if os.environ.get("MARKET_TERYT", "1") == "0":
        return None
    try:
        from app.tenders import _lookup_parcel_teryt

        return _lookup_parcel_teryt(gmina, None, number)
    except Exception:
        return None


def _parcel_number(title: str) -> str | None:
    match = re.search(
        r"(?:nr|dz\.?|działk\w*)\s*(\d+(?:/\d+)?)",
        title or "",
        re.I,
    )
    if match:
        return match.group(1)
    match = re.search(r"\((\d+(?:/\d+)?)\)", title or "")
    return match.group(1) if match else None


def _area_matches(label: str, item: dict) -> bool:
    needle = _fold(label)
    if not needle:
        return True
    blob = _fold(
        " ".join(
            str(item.get(key) or "")
            for key in ("gmina", "powiat", "wojewodztwo", "location_text", "title", "teryt")
        )
    )
    if needle in blob:
        return True
    tokens = [token for token in re.split(r"[^a-z0-9]+", needle) if token and token not in {"powiat", "gmina", "gm", "pow"}]
    blob_tokens = [token for token in re.split(r"[^a-z0-9]+", blob) if len(token) >= 4]
    if not tokens:
        return False
    return all(any(_token_match(token, other) for other in blob_tokens) for token in tokens)


def _token_match(left: str, right: str) -> bool:
    if left == right:
        return True
    if len(left) >= 6 and len(right) >= 6 and left[:6] == right[:6]:
        return True
    shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
    return len(shorter) >= 5 and longer.startswith(shorter)


def _fold(value: str) -> str:
    table = str.maketrans("ąćęłńóśźż", "acelnoszz")
    return (value or "").lower().translate(table)
