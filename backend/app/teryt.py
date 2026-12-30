"""Rejestr TERYT województwa mazowieckiego: powiaty i gminy.

Dane pochodzą z pliku GUS TERC i są wczytywane z backend/app/data/mazowieckie_teryt.json.
Generator: scripts/generate_mazowieckie_teryt.py
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

_DATA_PATH = Path(__file__).resolve().parent / "data" / "mazowieckie_teryt.json"
WOJ_TERYT = "14"
WOJ_NAME = "mazowieckie"

# Kod nieobecny w aktualnym TERC, wcześniej używany w aplikacji dla Warki.
LEGACY_GMINA_TERYT = {
    "140610": "140611",
}


@lru_cache(maxsize=1)
def load_registry() -> dict:
    payload = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    if not payload.get("powiaty") or not payload.get("gminy"):
        raise RuntimeError("Rejestr TERYT Mazowsza jest pusty.")
    return payload


def powiaty() -> list[dict]:
    return [dict(item) for item in load_registry()["powiaty"]]


def gminy() -> list[dict]:
    return [dict(item) for item in load_registry()["gminy"]]


def starostwa() -> list[dict]:
    return [item for item in powiaty() if item.get("has_starostwo")]


def canonical_gmina_teryt(code: str | None) -> str:
    digits = "".join(ch for ch in (code or "") if ch.isdigit())[:6]
    if digits in _gminy_by_teryt():
        return digits
    return LEGACY_GMINA_TERYT.get(digits, digits)


def gmina_by_teryt(code: str | None) -> dict | None:
    digits = canonical_gmina_teryt(code)
    if len(digits) != 6:
        return None
    found = _gminy_by_teryt().get(digits)
    return dict(found) if found else None


def powiat_by_teryt(code: str | None) -> dict | None:
    digits = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(digits) >= 4:
        digits = digits[:4]
    return _powiaty_by_teryt().get(digits)


def gminy_named(name: str | None) -> list[dict]:
    needle = (name or "").strip().lower()
    if not needle:
        return []
    return [dict(item) for item in _gminy_by_name().get(needle, [])]


def gmina_by_name(name: str | None) -> dict | None:
    found = gminy_named(name)
    if len(found) == 1:
        return found[0]
    return None


def powiat_by_name(name: str | None) -> dict | None:
    needle = _fold_powiat(name)
    if not needle:
        return None
    return _powiaty_by_name().get(needle)


def is_mazowieckie_teryt(code: str | None) -> bool:
    digits = "".join(ch for ch in (code or "") if ch.isdigit())
    return digits.startswith(WOJ_TERYT)


def powiat_names() -> set[str]:
    names = {item["name"].lower() for item in powiaty()}
    names.update({"warszawa", "m.st. warszawa", "warszawski"})
    return names


def gmina_names() -> set[str]:
    return {item["name"].lower() for item in gminy()}


def teryt_prefixes() -> set[str]:
    return {item["teryt"] for item in powiaty()}


def registry_summary() -> dict:
    data = load_registry()
    return {
        "wojewodztwo": data["wojewodztwo"]["name"],
        "teryt": data["wojewodztwo"]["teryt"],
        "stan_na": data.get("stan_na"),
        "powiaty": len(data["powiaty"]),
        "gminy": len(data["gminy"]),
        "starostwa": sum(1 for item in data["powiaty"] if item.get("has_starostwo")),
        "source": data.get("source"),
    }


def regions_payload() -> dict:
    grouped: dict[str, list[dict]] = {item["teryt"]: [] for item in powiaty()}
    for gmina in gminy():
        grouped.setdefault(gmina["powiat_teryt"], []).append(
            {
                "teryt": gmina["teryt"],
                "teryt7": gmina["teryt7"],
                "name": gmina["name"],
                "type": gmina["type"],
                "powiat": gmina["powiat"],
                "powiat_teryt": gmina["powiat_teryt"],
                "label": _gmina_label(gmina),
            }
        )
    items = []
    for powiat in powiaty():
        items.append(
            {
                "teryt": powiat["teryt"],
                "name": powiat["name"],
                "type": powiat["type"],
                "has_starostwo": powiat["has_starostwo"],
                "label": _powiat_label(powiat),
                "gminy": grouped.get(powiat["teryt"], []),
            }
        )
    return {
        "wojewodztwo": {
            "teryt": WOJ_TERYT,
            "name": WOJ_NAME,
            "label": "województwo mazowieckie",
        },
        "powiaty": items,
        "gminy_count": len(gminy()),
        "powiaty_count": len(powiaty()),
    }


def _gmina_label(gmina: dict) -> str:
    same = gminy_named(gmina["name"])
    if len(same) > 1:
        kind = {"miejska": "miasto", "wiejska": "gmina wiejska"}.get(gmina["type"], gmina["type"])
        return f"{gmina['name']} ({kind}, pow. {gmina['powiat']})"
    return gmina["name"]


def _powiat_label(powiat: dict) -> str:
    if powiat.get("type") == "miasto na prawach powiatu":
        return powiat["name"]
    return f"powiat {powiat['name']}"


def _fold_powiat(name: str | None) -> str:
    text = (name or "").strip().lower()
    for prefix in ("powiat ", "pow. ", "pow "):
        if text.startswith(prefix):
            text = text[len(prefix) :]
    return text.strip()


@lru_cache(maxsize=1)
def _gminy_by_teryt() -> dict[str, dict]:
    return {item["teryt"]: item for item in load_registry()["gminy"]}


@lru_cache(maxsize=1)
def _powiaty_by_teryt() -> dict[str, dict]:
    return {item["teryt"]: item for item in load_registry()["powiaty"]}


@lru_cache(maxsize=1)
def _gminy_by_name() -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {}
    for item in load_registry()["gminy"]:
        found.setdefault(item["name"].lower(), []).append(item)
    return found


@lru_cache(maxsize=1)
def _powiaty_by_name() -> dict[str, dict]:
    found = {}
    for item in load_registry()["powiaty"]:
        found[item["name"].lower()] = item
        if item["name"].lower() == "warszawa":
            found["warszawski"] = item
            found["m.st. warszawa"] = item
    return found
