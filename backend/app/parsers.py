"""Parsery odpowiedzi ULDK, KIEG i RCN. Bez wywołań sieci."""

from __future__ import annotations

import re
from datetime import date, datetime
from xml.etree import ElementTree

from shapely.geometry import Point, Polygon

# Klasy chronione przed łatwym odrolnieniem (I–III, z podziałem a/b).
PROTECTED_CLASSES = {"I", "II", "IIA", "IIB", "III", "IIIA", "IIIB"}
CLASS_RE = re.compile(r"III[ab]?|IV[ab]?|VI|II[ab]?|V|I", re.IGNORECASE)
TERYT_RE = re.compile(r"^\d{6}_\d\.\d{4}\..+")


def is_full_teryt(value: str) -> bool:
    return bool(TERYT_RE.match(value.strip()))


def parse_uldk(text: str, *, counted: bool) -> dict:
    """
    counted=True dla GetParcelByIdOrNr (pierwsza linia to liczba wyników).
    counted=False dla GetParcelById i GetParcelByXY (pierwsza linia to status, 0 = OK).
    """
    lines = [line.strip() for line in text.replace("\r", "").split("\n") if line.strip()]
    if not lines:
        return {"ok": False, "error": "Pusta odpowiedź ULDK", "rows": []}
    if counted:
        try:
            count = int(lines[0])
        except ValueError:
            return {"ok": False, "error": lines[0], "rows": []}
        if count <= 0:
            return {"ok": False, "error": "Nie znaleziono działki", "rows": []}
        rows = [_split_row(line) for line in lines[1 : 1 + count]]
        return {"ok": True, "rows": rows}
    status = lines[0]
    if status.startswith("-") or status.startswith("Błąd") or "brak wyników" in status.lower():
        detail = " ".join(lines)
        return {"ok": False, "error": detail or "Nie znaleziono działki", "rows": []}
    data_lines = lines[1:] if len(lines) > 1 else []
    if not data_lines and "|" in status:
        data_lines = [status]
    return {"ok": True, "rows": [_split_row(line) for line in data_lines]}


def _split_row(line: str) -> list[str]:
    return [part.strip() for part in line.split("|")]


def row_to_parcel(parts: list[str], fields: list[str]) -> dict:
    data = {name: (parts[i] if i < len(parts) else "") for i, name in enumerate(fields)}
    wkt = data.get("geom_wkt") or ""
    if ";" in wkt:
        wkt = wkt.split(";", 1)[1]
    data["geom_wkt"] = wkt
    data["teryt"] = data.get("teryt") or data.get("id") or ""
    return data


def parse_soil_contours(raw: str | None) -> dict:
    """Rozbija oznaczenie konturu z KIEG, np. 'RV,RIVb,W/RIVa'."""
    if not raw or not raw.strip():
        return {
            "raw": None,
            "tokens": [],
            "classes": [],
            "has_protected_soil_1_3": None,
        }
    tokens = [token.strip() for token in raw.split(",") if token.strip()]
    classes: list[str] = []
    protected = False
    for token in tokens:
        found = CLASS_RE.findall(token)
        for item in found:
            label = item.upper()
            if label not in classes:
                classes.append(label)
            if label in PROTECTED_CLASSES:
                protected = True
    return {
        "raw": raw.strip(),
        "tokens": tokens,
        "classes": classes,
        "has_protected_soil_1_3": protected if classes else None,
    }


_PARCEL_AREA_RE = re.compile(
    r"Pole pow(?:ierzchni)?\.?\s+w ewidencji gruntów\s*\(ha\)\s+([0-9]+(?:[.,][0-9]+)?)",
    re.IGNORECASE,
)
_ANY_HA_RE = re.compile(r"\(ha\)\s+([0-9]+(?:[.,][0-9]+)?)")
_TERYT_IN_KIEG_RE = re.compile(r"\d{6}_\d\.\d{4}\.[0-9]+(?:/[0-9]+)?")


def parse_kieg_html(text: str, teryt: str | None = None) -> dict:
    """Czyta powierzchnię ewidencyjną działki. Przy kilku obiektach wybiera wskazany TERYT."""
    plain = _strip_html(text)
    block = _kieg_block_for_teryt(plain, teryt) if teryt else plain
    contour = _between(block, "Oznaczenie konturu", "Data publikacji")
    area_ha = _kieg_area_ha(block)
    group = None
    group_match = re.search(r"Grupa rejestrowa\s+(\d+)", block)
    if group_match:
        group = group_match.group(1)
    use = _between(block, "Oznaczenie użytku", "Oznaczenie konturu")
    soil = parse_soil_contours(contour)
    identifier = None
    id_match = _TERYT_IN_KIEG_RE.search(block)
    if id_match:
        identifier = id_match.group(0)
    return {
        "plain": plain,
        "contour": contour,
        "use": use or None,
        "area_ha": area_ha,
        "area_m2": None if area_ha is None else round(area_ha * 10000, 1),
        "registry_group": group,
        "teryt": identifier,
        **soil,
        "ok": bool(contour or area_ha),
    }


def cadastral_area_consistent(ewid_m2, geom_m2, *, low: float = 0.75, high: float = 1.35) -> bool:
    """Odrzuca powierzchnię z konturu albo sąsiedniej działki, gdy mocno odbiega od geometrii."""
    if ewid_m2 is None or geom_m2 is None:
        return True
    try:
        ewid = float(ewid_m2)
        geom = float(geom_m2)
    except (TypeError, ValueError):
        return True
    if geom <= 0 or ewid <= 0:
        return True
    ratio = ewid / geom
    return low <= ratio <= high


def _kieg_area_ha(plain: str) -> float | None:
    match = _PARCEL_AREA_RE.search(plain or "")
    if not match:
        match = _ANY_HA_RE.search(plain or "")
    if not match:
        return None
    return float(match.group(1).replace(",", "."))


def _kieg_block_for_teryt(plain: str, teryt: str | None) -> str:
    if not teryt or not plain:
        return plain
    wanted = teryt.strip()
    starts = [match.start() for match in re.finditer(r"Identyfikator działki", plain)]
    if len(starts) <= 1:
        return plain
    blocks = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(plain)
        blocks.append(plain[start:end])
    for block in blocks:
        if wanted in block:
            return block
    return plain


def interpret_mpzp(text: str | None) -> dict:
    plain = _strip_html(text or "")
    lowered = plain.lower()
    if not plain or "serviceexception" in lowered or "exception" in lowered and "brak wyniku" not in lowered:
        if not plain:
            return {"has_mpzp": None, "symbol": None, "note": "KIMPZP nie zwróciło treści."}
        if "exception" in lowered or "serviceexception" in lowered:
            return {"has_mpzp": None, "symbol": None, "note": "Usługa KIMPZP zgłosiła błąd."}
    if "brak wyniku" in lowered:
        return {
            "has_mpzp": False,
            "symbol": None,
            "note": (
                "KIMPZP (granice planów i strefy wektorowe) nie ma obiektu w tym punkcie. "
                "Warstwa rastrowa planu nie udostępnia atrybutów, więc symbol z rysunku "
                "rastrowego pozostaje nieznany. To nie jest wypis z urzędu."
            ),
        }
    symbol = None
    symbol_match = re.search(r"\b([A-Z]{1,3}(?:[./-][0-9A-Z]{1,4})?)\b", plain)
    if symbol_match and symbol_match.group(1) not in {"HTML", "WMS"}:
        symbol = symbol_match.group(1)
    return {
        "has_mpzp": True,
        "symbol": symbol,
        "note": plain[:500],
    }


def interpret_plan_gml(strefa_xml: str | None, ouz_xml: str | None) -> dict:
    strefa_hit = _gml_has_feature(strefa_xml)
    ouz_hit = _gml_has_feature(ouz_xml)
    if strefa_xml is None and ouz_xml is None:
        return {
            "in_ouz": None,
            "symbol": None,
            "status": "brak_danych",
            "note": "Tego nie sprawdzono. Usługa planów ogólnych nie odpowiedziała.",
        }
    if strefa_hit is None or (strefa_xml and "ServiceException" in strefa_xml):
        return {
            "in_ouz": None,
            "symbol": None,
            "status": "brak_danych",
            "note": "Tego nie sprawdzono. Usługa planów ogólnych zgłosiła błąd.",
        }
    if not strefa_hit and not ouz_hit:
        return {
            "in_ouz": None,
            "symbol": None,
            "status": "brak_danych",
            "note": (
                "Tego nie sprawdzono. Krajowa usługa WMS planów ogólnych (GUGiK) nie zwróciła "
                "strefy ani obszaru uzupełnienia zabudowy w punkcie środkowym. Gmina może mieć "
                "uchwałę, której nie ma jeszcze w tej usłudze. Nie wynika z tego, czy działka dostanie "
                "warunki zabudowy."
            ),
        }
    symbol = _first_text_attr(strefa_xml) or _first_text_attr(ouz_xml)
    if ouz_hit:
        return {
            "in_ouz": True,
            "symbol": symbol,
            "status": "w_ouz",
            "note": (
                "Punkt środkowy wpada w warstwę obszaru uzupełnienia zabudowy planu ogólnego. "
                "To nie znaczy, że działka na pewno dostanie warunki zabudowy."
            ),
        }
    return {
        "in_ouz": False,
        "symbol": symbol,
        "status": "poza_ouz",
            "note": (
                "Jest strefa planu ogólnego, a warstwa obszaru uzupełnienia zabudowy nie ma tu obiektu. "
                "To nie oznacza, że warunki zabudowy odpadną — to nie jest decyzja gminy."
            ),
    }


def gml_feature_hit(xml: str | None) -> bool | None:
    """True = jest obiekt, False = pusta kolekcja, None = błąd albo brak odpowiedzi."""
    return _gml_has_feature(xml)


def rcn_area_to_m2(value: float | None) -> float | None:
    """
    RCN miesza jednostki. Ułamek albo liczba mniejsza niż 100 to hektary
    (0,92 ha działki 140605_5.0041.43 ma geometrię ok. 9088 m²).
    Większa liczba to metry kwadratowe (np. 14800).
    """
    if value is None:
        return None
    if value <= 0:
        return None
    if value < 100:
        return value * 10000.0
    return value


def parse_rcn_feature_collection(xml: str) -> tuple[list[dict], str | None]:
    """Zwraca działki-transakcje oraz adres następnej strony WFS, jeśli jest."""
    next_url = None
    next_match = re.search(r'\bnext="([^"]+)"', xml)
    if next_match:
        next_url = next_match.group(1).replace("&amp;", "&")
    members = xml.split("<wfs:member>")[1:]
    features = []
    for member in members:
        feature = _parse_rcn_member(member)
        if feature:
            features.append(feature)
    return features, next_url


def _parse_rcn_member(member: str) -> dict | None:
    def tag(name: str) -> str:
        match = re.search(rf"<ms:{name}>([^<]*)</ms:{name}>", member)
        return match.group(1).strip() if match else ""

    def time_in(name: str) -> str:
        match = re.search(
            rf"<ms:{name}\b[^>]*>\s*(?:<gml:timePosition>)?([^<]+)",
            member,
        )
        return match.group(1).strip() if match else ""

    price = _to_float(tag("TRAN_CENA_BRUTTO"))
    if price is None:
        return None
    pos = re.search(r"<gml:posList[^>]*>([^<]+)</gml:posList>", member)
    geom = None
    if pos:
        geom = _polygon_from_rcn_poslist(pos.group(1))
    area_raw = _to_float(tag("NIER_POW_GRUNTU")) or _to_float(tag("DZI_POW_EWID"))
    return {
        "transaction_id": tag("TRAN_LOKALNY_ID_IIP") or tag("TRAN_OZNACZENIE_TRANS"),
        "price": price,
        "document_date": _parse_date(time_in("DOK_DATA")),
        "kind": tag("NIER_RODZAJ"),
        "market": tag("TRAN_RODZAJ_TRANS"),
        "share": tag("NIER_UDZIAL"),
        "use": tag("DZI_SPOSOB_UZYT"),
        "mpzp": tag("DZI_PRZEZN_WMPZP"),
        "parcel_id": tag("DZI_ID_DZIALKI"),
        "area_raw": area_raw,
        "area_m2": rcn_area_to_m2(area_raw),
        "nier_area_raw": _to_float(tag("NIER_POW_GRUNTU")),
        "geom": geom,
        "buyer": tag("TRAN_KUPUJACY"),
        "seller": tag("TRAN_SPRZEDAJACY"),
    }


def _polygon_from_rcn_poslist(text: str):
    """WFS RCN podaje pary (północ, wschód), a EPSG:2180 w ULDK to (wschód, północ)."""
    nums = [float(item) for item in text.split()]
    if len(nums) < 6:
        return None
    coords = [(nums[i + 1], nums[i]) for i in range(0, len(nums) - 1, 2)]
    if coords[0] != coords[-1]:
        coords.append(coords[0])
    try:
        poly = Polygon(coords)
    except Exception:
        return None
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.is_empty:
        return None
    return poly


def _gml_has_feature(xml: str | None) -> bool | None:
    if xml is None:
        return None
    if "ServiceException" in xml or "ExceptionReport" in xml:
        return None
    if "featureMember" in xml and "null>unknown" not in xml:
        return True
    # MapServer zwraca pusty msGMLOutput, gdy warstwa nie ma obiektu.
    if "<msGMLOutput" in xml or "FeatureCollection" in xml:
        # Pusta kolekcja GeoServera ma boundedBy/null i zero featureMember.
        if "featureMember" in xml:
            return True
        return False
    if xml.strip() == "":
        return False
    return None


def _first_text_attr(xml: str | None) -> str | None:
    if not xml:
        return None
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        return None
    for element in root.iter():
        if element.text and element.text.strip() and element.tag.split("}")[-1].lower() in {
            "symbol",
            "oznaczenie",
            "nazwa",
            "name",
            "strefa",
        }:
            return element.text.strip()[:80]
    return None


def _strip_html(text: str) -> str:
    text = re.sub(r"<script[\s\S]*?</script>", " ", text, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _between(text: str, start: str, end: str) -> str | None:
    match = re.search(re.escape(start) + r"\s+(.+?)\s+" + re.escape(end), text)
    if not match:
        return None
    value = match.group(1).strip()
    return value or None


def _to_float(value: str) -> float | None:
    if not value:
        return None
    try:
        return float(value.replace(",", ".").replace(" ", ""))
    except ValueError:
        return None


def _parse_date(value: str) -> date | None:
    if not value:
        return None
    raw = value[:10]
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None


def point_2180_from_poslist_pair(northing: float, easting: float) -> Point:
    return Point(easting, northing)
