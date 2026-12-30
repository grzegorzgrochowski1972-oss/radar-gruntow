"""Gminy województwa mazowieckiego oraz źródła BIP procedur planu.

Przybliżone okno WGS84 służy wyłącznie do zapytania WFS Rejestru Urbanistycznego.
Wynik jest potem filtrowany kodem TERYT w identyfikatorze aktu.
Gminy bez znanego okna są skanowane przez EZiUDP, ATOM i BIP.
"""

from __future__ import annotations

from app.bip_registry import generated_tender_sources
from app.tender_sources import SOURCES
from app.teryt import gmina_by_name as teryt_gmina_by_name
from app.teryt import gmina_by_teryt as teryt_gmina_by_teryt
from app.teryt import gminy as teryt_gminy
from app.teryt import regions_payload

# Zachowane okna dla gmin z wcześniejszego zasięgu. Reszta korzysta z usług po TERYT.
_BBOX = {
    "141801": (51.90, 21.05, 52.08, 21.32),
    "141802": (52.04, 21.05, 52.13, 21.22),
    "141803": (52.04, 20.86, 52.12, 21.02),
    "141804": (51.98, 20.86, 52.12, 21.14),
    "141805": (51.90, 20.90, 52.02, 21.08),
    "141806": (51.90, 20.76, 52.02, 20.96),
    "140601": (51.76, 20.74, 51.88, 20.90),
    "140602": (51.70, 20.60, 51.84, 20.80),
    "140603": (51.82, 21.00, 51.96, 21.20),
    "140604": (51.68, 20.80, 51.80, 20.96),
    "140605": (51.81, 20.76, 51.94, 21.02),
    "140606": (51.76, 20.86, 51.88, 21.06),
    "140607": (51.62, 20.64, 51.76, 20.84),
    "140608": (51.54, 20.48, 51.70, 20.70),
    "140609": (51.84, 20.68, 51.96, 20.86),
    "140611": (51.70, 21.10, 51.86, 21.30),
}


def _as_catalog_row(item: dict) -> dict:
    return {
        "teryt": item["teryt"],
        "name": item["name"],
        "county": item["powiat"],
        "powiat": item["powiat"],
        "powiat_teryt": item["powiat_teryt"],
        "type": item["type"],
        "bbox": _BBOX.get(item["teryt"]),
        "label": _LABELS.get(item["teryt"], item["name"]),
    }


_LABELS = {
    gmina["teryt"]: gmina["label"]
    for powiat in regions_payload()["powiaty"]
    for gmina in powiat["gminy"]
}

GMINY: list[dict] = [_as_catalog_row(item) for item in teryt_gminy()]

_BY_TERYT = {item["teryt"]: item for item in GMINY}
_BY_NAME = {}
for item in GMINY:
    _BY_NAME.setdefault(item["name"].lower(), []).append(item)

# Dodatkowe działy BIP z procedurą planu, poza listą przetargów.
EXTRA_BIP = [
    {
        "id": "grojec-pog-konsultacje",
        "name": "BIP Grójec — plan ogólny, konsultacje",
        "url": "https://bip.grojecmiasto.pl/wiadomosci/19956/lista/1",
        "platform": "html",
        "gmina": "Grójec",
        "powiat": "grójecki",
        "teryt_gmina": "1406053",
    },
    {
        "id": "grojec-pog-projekt",
        "name": "BIP Grójec — projekt planu ogólnego",
        "url": "https://bip.grojecmiasto.pl/wiadomosci/19957/lista/1",
        "platform": "html",
        "gmina": "Grójec",
        "powiat": "grójecki",
        "teryt_gmina": "1406053",
    },
    {
        "id": "piaseczno-obwieszczenia",
        "name": "BIP Piaseczno — obwieszczenia architektoniczne",
        "url": "https://bip.piaseczno.eu/",
        "platform": "html",
        "gmina": "Piaseczno",
        "powiat": "piaseczyński",
        "teryt_gmina": "1418043",
    },
]


def gmina_by_teryt(code: str | None) -> dict | None:
    from app.teryt import canonical_gmina_teryt

    digits = canonical_gmina_teryt(code)
    found = _BY_TERYT.get(digits)
    return dict(found) if found else None


def gmina_by_name(name: str | None) -> dict | None:
    matches = _BY_NAME.get((name or "").strip().lower()) or []
    if len(matches) == 1:
        return dict(matches[0])
    known = teryt_gmina_by_name(name)
    if known:
        return gmina_by_teryt(known["teryt"])
    return None


def catalog_gminy() -> list[dict]:
    return [dict(item) for item in GMINY]


def bip_sources_for_gmina(gmina_teryt: str) -> list[dict]:
    code = "".join(ch for ch in (gmina_teryt or "") if ch.isdigit())[:6]
    found = []
    seen = set()
    pool = list(SOURCES) + EXTRA_BIP + generated_tender_sources()
    for source in pool:
        if source.get("enabled") is False:
            continue
        raw = str(source.get("teryt_gmina") or "")
        digits = "".join(ch for ch in raw if ch.isdigit())[:6]
        if digits != code:
            continue
        url = source.get("url")
        if not url or url in seen:
            continue
        platform = source.get("platform") or "html"
        if platform not in {"html", "rss", "spa"}:
            continue
        seen.add(url)
        found.append(
            {
                "id": source.get("id") or url,
                "name": source.get("name") or url,
                "url": url,
                "platform": platform,
                "menu_id": source.get("menu_id"),
                "gmina": source.get("gmina"),
                "powiat": source.get("powiat"),
                "teryt_gmina": code,
            }
        )
    return found


def extra_gmina_stub(gmina_teryt: str, *, name: str | None = None, county: str | None = None) -> dict:
    known = gmina_by_teryt(gmina_teryt)
    if known:
        return dict(known)
    digits = "".join(ch for ch in (gmina_teryt or "") if ch.isdigit())[:6]
    registry = teryt_gmina_by_teryt(digits)
    if registry:
        return _as_catalog_row(registry)
    return {
        "teryt": digits,
        "name": name or digits,
        "county": county,
        "bbox": None,
    }
