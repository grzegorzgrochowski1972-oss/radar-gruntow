"""Harmonogram w procesie strony: skan rejestrów planu, porównanie działek, alerty."""

from __future__ import annotations

import logging
import os
import threading
import time

from shapely import wkt as shapely_wkt

from app.db import connect, ensure_db, get_parcel
from app.plan_catalog import catalog_gminy, extra_gmina_stub, gmina_by_teryt
from app.plan_detect import scan_gmina
from app.plan_diff import diff_zones
from app.plan_store import (
    parcel_watches_for_gmina,
    save_impact,
    watched_gmina_codes,
)
from app.plan_alerts import dispatch_event_alerts
from app.zoning import analyze_zoning, serializable_zoning

log = logging.getLogger(__name__)

_INTERVAL_S = int(os.environ.get("PLAN_MONITOR_INTERVAL_S", str(6 * 60 * 60)))
_START_DELAY_S = int(os.environ.get("PLAN_MONITOR_DELAY_S", "25"))
_thread: threading.Thread | None = None
_lock = threading.Lock()
_running = False
_last_result: dict | None = None
_zoning_impl = None  # test hook
_scan_impl = None  # test hook


def set_zoning_impl(impl) -> None:
    global _zoning_impl
    _zoning_impl = impl


def set_scan_impl(impl) -> None:
    global _scan_impl
    _scan_impl = impl


def start_plan_monitor() -> None:
    if os.environ.get("PLAN_MONITOR_BACKGROUND", "1") == "0":
        return
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        _thread = threading.Thread(target=_loop, name="plan-monitor", daemon=True)
        _thread.start()


def monitor_status() -> dict:
    return {
        "running": _running,
        "last": _last_result,
        "interval_s": _INTERVAL_S,
    }


def run_plan_monitor(*, gminy: list[dict] | None = None) -> dict:
    global _running, _last_result
    with _lock:
        if _running:
            return _last_result or {"ok": False, "note": "Skan planów już trwa."}
        _running = True
    started = time.time()
    created = []
    errors = []
    alerts = 0
    try:
        targets = gminy if gminy is not None else _gminy_to_scan()
        for gmina in targets:
            scanner = _scan_impl or scan_gmina
            result = scanner(gmina)
            errors.extend(result.get("errors") or [])
            for event in result.get("events") or []:
                created.append(event)
                try:
                    _compute_impacts(event)
                except Exception:
                    log.warning("Nie porównano stref dla zdarzenia %s.", event.get("id"))
                try:
                    alerts += dispatch_event_alerts(event)
                except Exception:
                    log.warning("Alert planu nie wyszedł dla zdarzenia %s.", event.get("id"))
        payload = {
            "ok": True,
            "gminy": len(targets),
            "events": len(created),
            "alerts": alerts,
            "errors": errors[:20],
            "elapsed_s": round(time.time() - started, 1),
        }
        _last_result = payload
        return payload
    finally:
        with _lock:
            _running = False


def parcel_plan_context(teryt: str, report: dict | None = None) -> dict:
    from app.eziudp import gmina_teryt_from_parcel
    from app.plan_store import impacts_for_parcel, pending_events_for_gmina

    gmina = gmina_teryt_from_parcel(teryt)
    events = pending_events_for_gmina(gmina) if gmina else []
    impacts = impacts_for_parcel(teryt)
    changed = [item for item in impacts if item.get("przeznaczenie_changed")]
    return {
        "gmina_teryt": gmina,
        "pending": events,
        "impacts": impacts,
        "przeznaczenie_changed": bool(changed),
        "latest_change": changed[0] if changed else None,
        "commune": (report or {}).get("commune"),
        "county": (report or {}).get("county"),
    }


def _loop() -> None:
    time.sleep(max(1, _START_DELAY_S))
    while True:
        try:
            run_plan_monitor()
        except Exception:
            log.warning("Skan zmian planów nie powiódł się.")
        time.sleep(max(60, _INTERVAL_S))


def _gminy_to_scan() -> list[dict]:
    """Skanuje tylko gminy, które ktoś obserwuje. Katalog województwa nie jest odpytywany w całości."""
    try:
        codes = watched_gmina_codes()
    except Exception:
        codes = []
    found = []
    seen = set()
    for code in codes:
        digits = "".join(ch for ch in (code or "") if ch.isdigit())[:6]
        if len(digits) != 6 or digits in seen:
            continue
        seen.add(digits)
        found.append(gmina_by_teryt(digits) or extra_gmina_stub(digits))
    return found


def _compute_impacts(event: dict) -> None:
    watches = parcel_watches_for_gmina(event["gmina_teryt"])
    if not watches:
        return
    interesting = event.get("event_type") in {
        "dataset_new",
        "dataset_changed",
        "wylozenie",
        "konsultacje",
        "uchwalenie",
        "przystapienie",
    }
    if not interesting:
        return
    seen = set()
    for watch in watches:
        teryt = watch.get("teryt")
        if not teryt or teryt in seen:
            continue
        seen.add(teryt)
        diff = _diff_watched_parcel(teryt)
        save_impact(event["id"], teryt, diff)


def _diff_watched_parcel(teryt: str) -> dict:
    report = None
    try:
        report = get_parcel(teryt)
    except Exception:
        report = None
    old = (report or {}).get("zoning")
    geom = _parcel_geom(teryt)
    if geom is None:
        return diff_zones(old, None)
    try:
        if _zoning_impl is not None:
            fresh = _zoning_impl(teryt, geom)
        else:
            fresh = serializable_zoning(analyze_zoning(geom, parcel_teryt=teryt))
    except Exception:
        fresh = None
    return diff_zones(old, fresh)


def _parcel_geom(teryt: str):
    try:
        ensure_db()
        with connect() as conn:
            row = conn.execute(
                "SELECT ST_AsText(geom) AS wkt FROM parcels WHERE teryt = %s",
                (teryt,),
            ).fetchone()
    except Exception:
        return None
    if not row or not row.get("wkt"):
        return None
    try:
        return shapely_wkt.loads(row["wkt"])
    except Exception:
        return None
