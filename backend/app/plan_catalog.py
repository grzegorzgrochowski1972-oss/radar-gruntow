"""Gminy powiatów piaseczyńskiego i grójeckiego oraz źródła BIP procedur planu.

Przybliżone okno WGS84 służy wyłącznie do zapytania WFS Rejestru Urbanistycznego.
Wynik jest potem filtrowany kodem TERYT w identyfikatorze aktu.
"""

from __future__ import annotations

from app.tender_sources import SOURCES

GMINY: list[dict] = [
    {"teryt": "141801", "name": "Góra Kalwaria", "county": "piaseczyński",
     "bbox": (51.90, 21.05, 52.08, 21.32)},
    {"teryt": "141802", "name": "Konstancin-Jeziorna", "county": "piaseczyński",
     "bbox": (52.04, 21.05, 52.13, 21.22)},
    {"teryt": "141803", "name": "Lesznowola", "county": "piaseczyński",
     "bbox": (52.04, 20.86, 52.12, 21.02)},
    {"teryt": "141804", "name": "Piaseczno", "county": "piaseczyński",
     "bbox": (51.98, 20.86, 52.12, 21.14)},
    {"teryt": "141805", "name": "Prażmów", "county": "piaseczyński",
     "bbox": (51.90, 20.90, 52.02, 21.08)},
    {"teryt": "141806", "name": "Tarczyn", "county": "piaseczyński",
     "bbox": (51.90, 20.76, 52.02, 20.96)},
    {"teryt": "140601", "name": "Belsk Duży", "county": "grójecki",
     "bbox": (51.76, 20.74, 51.88, 20.90)},
    {"teryt": "140602", "name": "Błędów", "county": "grójecki",
     "bbox": (51.70, 20.60, 51.84, 20.80)},
    {"teryt": "140603", "name": "Chynów", "county": "grójecki",
     "bbox": (51.82, 21.00, 51.96, 21.20)},
    {"teryt": "140604", "name": "Goszczyn", "county": "grójecki",
     "bbox": (51.68, 20.80, 51.80, 20.96)},
    {"teryt": "140605", "name": "Grójec", "county": "grójecki",
     "bbox": (51.81, 20.76, 51.94, 21.02)},
    {"teryt": "140606", "name": "Jasieniec", "county": "grójecki",
     "bbox": (51.76, 20.86, 51.88, 21.06)},
    {"teryt": "140607", "name": "Mogielnica", "county": "grójecki",
     "bbox": (51.62, 20.64, 51.76, 20.84)},
    {"teryt": "140608", "name": "Nowe Miasto nad Pilicą", "county": "grójecki",
     "bbox": (51.54, 20.48, 51.70, 20.70)},
    {"teryt": "140609", "name": "Pniewy", "county": "grójecki",
     "bbox": (51.84, 20.68, 51.96, 20.86)},
    {"teryt": "140610", "name": "Warka", "county": "grójecki",
     "bbox": (51.70, 21.10, 51.86, 21.30)},
]

_BY_TERYT = {item["teryt"]: item for item in GMINY}
_BY_NAME = {item["name"].lower(): item for item in GMINY}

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
    digits = "".join(ch for ch in (code or "") if ch.isdigit())[:6]
    return _BY_TERYT.get(digits)


def gmina_by_name(name: str | None) -> dict | None:
    return _BY_NAME.get((name or "").strip().lower())


def catalog_gminy() -> list[dict]:
    return [dict(item) for item in GMINY]


def bip_sources_for_gmina(gmina_teryt: str) -> list[dict]:
    code = "".join(ch for ch in (gmina_teryt or "") if ch.isdigit())[:6]
    found = []
    seen = set()
    for source in list(SOURCES) + EXTRA_BIP:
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
    return {
        "teryt": digits,
        "name": name or digits,
        "county": county,
        "bbox": None,
    }
