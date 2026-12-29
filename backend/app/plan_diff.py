"""Porównanie przeznaczenia działki przed i po zmianie planu.

Zmiana strefy SR → SJ albo klasy rolna → budowlana jest oznaczana jako
zmiana przeznaczenia. Brak wektora po którejkolwiek stronie zostawia brak danych.
"""

from __future__ import annotations

from app.zoning import POG_DESCRIPTIONS

BUILDING = "building"
AGRICULTURAL = "agricultural"
ROAD = "road"


def zone_snapshot(zoning: dict | None) -> dict:
    item = zoning or {}
    if not item.get("available"):
        return {
            "available": False,
            "symbol": None,
            "class": None,
            "label": None,
            "building_m2": None,
            "agricultural_m2": None,
            "road_m2": None,
            "mpzp_symbols": [],
        }
    symbol = item.get("dominant_symbol")
    if not symbol:
        pog = item.get("pog_zones") or []
        if pog:
            symbol = pog[0].get("symbol") or pog[0].get("code")
    klass = _dominant_class(item)
    return {
        "available": True,
        "symbol": symbol,
        "class": klass,
        "label": zone_label(symbol, klass),
        "building_m2": item.get("building_m2"),
        "agricultural_m2": item.get("agricultural_m2"),
        "road_m2": item.get("road_m2"),
        "mpzp_symbols": list(item.get("mpzp_symbols") or []),
    }


def diff_zones(old: dict | None, new: dict | None) -> dict:
    before = zone_snapshot(old) if old and "available" in (old or {}) else (old or zone_snapshot(None))
    after = zone_snapshot(new) if new and "available" in (new or {}) else (new or zone_snapshot(None))
    if "label" not in before:
        before = zone_snapshot(old)
    if "label" not in after:
        after = zone_snapshot(new)

    if not before.get("available") or not after.get("available"):
        return {
            "change_kind": "brak_danych",
            "przeznaczenie_changed": False,
            "old_zone": before.get("label"),
            "new_zone": after.get("label"),
            "old_class": before.get("class"),
            "new_class": after.get("class"),
            "summary": "Brak danych do porównania stref. Nie zgaduje się zmiany przeznaczenia.",
            "old": before,
            "new": after,
        }

    old_symbol = (before.get("symbol") or "").upper() or None
    new_symbol = (after.get("symbol") or "").upper() or None
    old_class = before.get("class")
    new_class = after.get("class")
    symbol_changed = bool(old_symbol and new_symbol and old_symbol != new_symbol)
    class_changed = bool(old_class and new_class and old_class != new_class)
    farm_to_build = old_class == AGRICULTURAL and new_class == BUILDING
    build_to_farm = old_class == BUILDING and new_class == AGRICULTURAL
    przeznaczenie = symbol_changed or class_changed or farm_to_build or build_to_farm

    if przeznaczenie:
        summary = (
            f"Zmiana przeznaczenia: {before.get('label') or 'brak strefy'} → "
            f"{after.get('label') or 'brak strefy'}."
        )
        kind = "zmiana_przeznaczenia"
    else:
        summary = "Porównanie stref nie wykazało zmiany przeznaczenia na tej działce."
        kind = "bez_zmiany"

    return {
        "change_kind": kind,
        "przeznaczenie_changed": przeznaczenie,
        "old_zone": before.get("label"),
        "new_zone": after.get("label"),
        "old_class": old_class,
        "new_class": new_class,
        "old_symbol": old_symbol,
        "new_symbol": new_symbol,
        "summary": summary,
        "old": before,
        "new": after,
    }


def zone_label(symbol: str | None, klass: str | None) -> str | None:
    code = (symbol or "").upper() or None
    if code and code in POG_DESCRIPTIONS:
        return f"{code} — {POG_DESCRIPTIONS[code]}"
    if code:
        return code
    return {
        BUILDING: "strefa budowlana",
        AGRICULTURAL: "strefa rolna / niebudowlana",
        ROAD: "droga",
        "other": "inna strefa",
    }.get(klass or "")


def _dominant_class(zoning: dict) -> str | None:
    building = float(zoning.get("building_m2") or 0)
    agricultural = float(zoning.get("agricultural_m2") or 0)
    road = float(zoning.get("road_m2") or 0)
    ranked = (
        (building, BUILDING),
        (agricultural, AGRICULTURAL),
        (road, ROAD),
    )
    area, klass = max(ranked, key=lambda item: item[0])
    if area > 1:
        return klass
    zones = zoning.get("zones") or []
    if zones:
        return zones[0].get("class")
    return None
