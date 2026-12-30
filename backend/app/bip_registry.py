"""Źródła BIP gmin i starostw Mazowsza, wygenerowane i sprawdzone skryptem."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

_DATA_PATH = Path(__file__).resolve().parent / "data" / "mazowieckie_bip.json"


@lru_cache(maxsize=1)
def load_bip_registry() -> dict:
    if not _DATA_PATH.exists():
        return {"units": [], "coverage": {}}
    return json.loads(_DATA_PATH.read_text(encoding="utf-8"))


def bip_units() -> list[dict]:
    return [dict(item) for item in load_bip_registry().get("units") or []]


def generated_tender_sources() -> list[dict]:
    sources = []
    for unit in bip_units():
        url = (unit.get("url") or "").strip()
        enabled = bool(unit.get("enabled")) and bool(url)
        kind = unit.get("kind")
        if kind == "gmina":
            name = f"BIP {unit['name']}"
            gmina = unit["name"]
            teryt_gmina = unit.get("teryt7") or unit.get("teryt")
        else:
            name = f"BIP Starostwo {unit['name']}"
            gmina = None
            teryt_gmina = None
        note = unit.get("disabled_reason") or "BIP jednostki samorządu z rejestru Mazowsza."
        sources.append(
            {
                "id": unit["id"],
                "name": name,
                "url": url,
                "platform": unit.get("platform") or "html",
                "powiat": unit.get("powiat"),
                "gmina": gmina,
                "teryt_gmina": teryt_gmina,
                "teryt_powiat": unit.get("powiat_teryt") or unit.get("teryt"),
                "enabled": enabled,
                "disabled_reason": None if enabled else (unit.get("disabled_reason") or "Źródło wyłączone."),
                "note": note if enabled else f"Wyłączone: {note}",
                "generated": True,
            }
        )
    return sources


def coverage_report() -> dict:
    stored = dict(load_bip_registry().get("coverage") or {})
    units = bip_units()
    if units:
        gminy = [item for item in units if item.get("kind") == "gmina"]
        starostwa = [item for item in units if item.get("kind") == "starostwo"]
        stored = {
            "gminy_total": len(gminy),
            "gminy_active": sum(1 for item in gminy if item.get("enabled")),
            "gminy_disabled": sum(1 for item in gminy if not item.get("enabled")),
            "starostwa_total": len(starostwa),
            "starostwa_active": sum(1 for item in starostwa if item.get("enabled")),
            "starostwa_disabled": sum(1 for item in starostwa if not item.get("enabled")),
        }
    stored["generated_at"] = load_bip_registry().get("generated_at")
    stored["source"] = load_bip_registry().get("source")
    return stored
