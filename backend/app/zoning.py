"""Przecięcie działki z gminnym POG i MPZP. Bez usługi nie zgadujemy stref."""

from __future__ import annotations

import json
import logging
import re
from xml.etree import ElementTree as ET

import httpx
from pyproj import Transformer
from shapely.geometry import MultiPolygon, Polygon, mapping
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform, unary_union
from shapely.validation import make_valid

from app.config import HTTP_TIMEOUT, USER_AGENT
from app.eziudp import discover_gmina_services, gmina_teryt_from_parcel
from app.geometry import as_multipolygon, shape_metrics

log = logging.getLogger(__name__)

TO_4326 = Transformer.from_crs(2180, 4326, always_xy=True)
ZONE_GEOJSON_DECIMALS = 6
ZONE_SIMPLIFY_M = 0.35
ZONE_SIMPLIFY_VERTEX_LIMIT = 280

ZONE_GEOJSON_META = {
    "building": {"class": "building", "label": "strefa budowlana"},
    "non_building": {"class": "non_building", "label": "strefa rolna / niebudowlana"},
    "road": {"class": "road", "label": "droga"},
    "ouz": {"class": "ouz", "label": "OUZ"},
}

POG_BUILDING = {"SW", "SJ", "SZ", "SU", "SH", "SP"}
POG_ROAD = {"SK", "SI"}
POG_FARM = {"SR"}
POG_OPEN = {"SO", "SN", "SC", "SG"}

POG_DESCRIPTIONS = {
    "SW": "strefa wielofunkcyjna z zabudową mieszkaniową wielorodzinną",
    "SJ": "strefa wielofunkcyjna z zabudową mieszkaniową jednorodzinną",
    "SZ": "strefa wielofunkcyjna z zabudową zagrodową",
    "SU": "strefa usługowa",
    "SH": "strefa handlu wielkopowierzchniowego",
    "SP": "strefa gospodarcza",
    "SR": "strefa produkcji rolniczej",
    "SI": "strefa infrastrukturalna",
    "SN": "strefa zieleni i rekreacji",
    "SC": "strefa cmentarzy",
    "SG": "strefa górnictwa",
    "SO": "strefa otwarta",
    "SK": "strefa komunikacji",
}

_ROAD_HINTS = ("drog", "komunik", "kdd", "kdl", "kdz", "kdg", "kdr", "kdw", "kdx", "pieszo", "ciag")
_BUILDING_HINTS = (
    "zabudow",
    "mieszkan",
    "uslug",
    "usług",
    "zagrod",
    "produkcj",
    "przemys",
)


def analyze_zoning(
    parcel_geom: BaseGeometry,
    *,
    parcel_teryt: str,
    http: httpx.Client | None = None,
    radius_m: float = 80.0,
) -> dict:
    gmina = gmina_teryt_from_parcel(parcel_teryt)
    empty = unavailable_zoning("Brak kodu TERYT gminy, więc usługi planistyczne nie są pobierane.")
    if not gmina:
        return empty
    discovered = discover_gmina_services(gmina, http=http)
    owns = http is None
    client = http or httpx.Client(
        timeout=max(HTTP_TIMEOUT, 35),
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
    )
    try:
        return _analyze_with_client(client, parcel_geom, gmina, discovered, radius_m=radius_m)
    finally:
        if owns:
            client.close()


def unavailable_zoning(note: str) -> dict:
    return {
        "available": False,
        "split": False,
        "gmina_teryt": None,
        "source": None,
        "parcel_area_m2": None,
        "building_m2": None,
        "agricultural_m2": None,
        "road_m2": None,
        "other_m2": None,
        "ouz_m2": None,
        "ouz_pct": None,
        "in_ouz": None,
        "zones": [],
        "mpzp_zones": [],
        "building_shape": None,
        "note": note,
        "pog_note": note,
        "mpzp_note": note,
        "features": {"pog": [], "ouz": [], "mpzp": []},
        "zone_geojson": empty_zone_geojson(),
    }


def split_parcel_by_zones(
    parcel_geom: BaseGeometry,
    pog_features: list[dict],
    mpzp_features: list[dict],
    ouz_features: list[dict],
) -> dict:
    """Liczy przecięcia. `features` mają geom w EPSG:2180."""
    parcel = _as_area(parcel_geom)
    parcel_area = float(parcel.area)
    if parcel_area <= 0:
        return unavailable_zoning("Geometria działki nie ma powierzchni.")

    pog_parts = _intersections(parcel, pog_features, kind="pog")
    mpzp_parts = _intersections(parcel, mpzp_features, kind="mpzp")
    ouz_parts = _intersections(parcel, ouz_features, kind="ouz")

    classified = _classify_parts(pog_parts, mpzp_parts, parcel_area)
    ouz_geom = _union([item["geom"] for item in ouz_parts])
    ouz_area = float(parcel.intersection(ouz_geom).area) if ouz_geom is not None else 0.0

    building_geom = classified["building_geom"]
    agricultural_geom = classified["agricultural_geom"]
    road_geom = classified["road_geom"]
    ouz_clip = parcel.intersection(ouz_geom) if ouz_geom is not None else None
    building_shape = None
    if building_geom is not None and not building_geom.is_empty and building_geom.area > 1:
        try:
            building_shape = shape_metrics(as_multipolygon(building_geom))
        except Exception:
            building_shape = None

    zones = classified["zones"]
    pog_zones = [_public_zone(item, source="pog") for item in pog_parts]
    building_m2 = classified["building_m2"]
    agricultural_m2 = classified["agricultural_m2"]
    road_m2 = classified["road_m2"]
    other_m2 = classified["other_m2"]
    split = building_m2 > 1 and (agricultural_m2 > 1 or road_m2 > 1 or other_m2 > 1)

    symbols = [item.get("symbol") for item in pog_zones if item.get("symbol")]
    mpzp_labels = [item.get("code") for item in mpzp_parts if item.get("code")]
    ouz_codes = [item.get("code") for item in ouz_parts if item.get("code")]
    return {
        "available": True,
        "split": split,
        "parcel_area_m2": round(parcel_area, 1),
        "building_m2": round(building_m2, 1),
        "agricultural_m2": round(agricultural_m2, 1),
        "road_m2": round(road_m2, 1),
        "other_m2": round(other_m2, 1),
        "ouz_m2": round(ouz_area, 1),
        "ouz_pct": round(100.0 * ouz_area / parcel_area, 1) if parcel_area else None,
        "ouz_codes": ouz_codes,
        "in_ouz": ouz_area > 1,
        "zones": zones,
        "pog_zones": pog_zones,
        "mpzp_zones": [
            {
                "code": item.get("code"),
                "description": item.get("description"),
                "area_m2": item["area_m2"],
                "pct": item["pct"],
                "class": item.get("class"),
            }
            for item in mpzp_parts
        ],
        "building_shape": building_shape,
        "dominant_symbol": symbols[0] if symbols else None,
        "mpzp_symbols": mpzp_labels,
        "note": _split_note(split, building_m2, agricultural_m2, road_m2, ouz_area, parcel_area),
        "pog_note": _pog_note(pog_zones, ouz_area, ouz_codes),
        "mpzp_note": _mpzp_note(mpzp_parts, parcel_area),
        "features": {
            "pog": pog_features,
            "ouz": ouz_features,
            "mpzp": mpzp_features,
        },
        "zone_geojson": zone_geojson_wgs84(
            {
                "building": building_geom,
                "non_building": agricultural_geom,
                "road": road_geom,
                "ouz": ouz_clip,
            }
        ),
    }


def classify_point_against_zoning(geom: BaseGeometry | None, zoning: dict) -> str | None:
    """building / agricultural / road / other albo None, gdy nie da się rozstrzygnąć."""
    if geom is None or geom.is_empty or not zoning or not zoning.get("available"):
        return None
    features = zoning.get("features") or {}
    pog = features.get("pog") or []
    mpzp = features.get("mpzp") or []
    probe = geom if geom.geom_type != "Point" else geom.buffer(8)
    mpzp_hits = _intersections(probe, mpzp, kind="mpzp")
    if mpzp_hits:
        kind = mpzp_hits[0]["class"]
        if kind:
            return kind
    pog_hits = _intersections(probe, pog, kind="pog")
    if pog_hits:
        return pog_hits[0]["class"]
    return None


def parse_wfs_gml(xml: str, *, kind: str) -> list[dict]:
    if not xml or "Exception" in xml[:400] and "featureMember" not in xml:
        raise ValueError("WFS zwrócił błąd zamiast obiektów.")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError(f"Nieczytelny GML: {exc}") from exc
    features = []
    for member in root.iter():
        if _local(member.tag) not in {"featureMember", "member"}:
            continue
        children = list(member)
        if not children:
            continue
        parsed = _parse_feature(children[0], kind=kind)
        if parsed:
            features.append(parsed)
    return features


def fetch_wfs_features(
    http: httpx.Client,
    url: str,
    typename: str,
    bbox: tuple[float, float, float, float],
    *,
    kind: str,
) -> list[dict]:
    minx, miny, maxx, maxy = bbox
    params = {
        "SERVICE": "WFS",
        "VERSION": "1.0.0",
        "REQUEST": "GetFeature",
        "TYPENAME": typename,
        "SRSNAME": "EPSG:2180",
        "BBOX": f"{minx},{miny},{maxx},{maxy}",
    }
    response = http.get(url, params=params, timeout=max(HTTP_TIMEOUT, 40))
    response.raise_for_status()
    response.encoding = "utf-8"
    return parse_wfs_gml(response.text, kind=kind)


def _analyze_with_client(http, parcel_geom, gmina, discovered, *, radius_m: float) -> dict:
    parcel = _as_area(parcel_geom)
    minx, miny, maxx, maxy = parcel.bounds
    bbox = (minx - radius_m, miny - radius_m, maxx + radius_m, maxy + radius_m)
    pog_svc = discovered.get("pog") or {}
    mpzp_svc = discovered.get("mpzp") or {}
    pog_features: list[dict] = []
    ouz_features: list[dict] = []
    mpzp_features: list[dict] = []
    errors = []

    if pog_svc.get("wfs"):
        try:
            pog_features = fetch_wfs_features(
                http, pog_svc["wfs"], "ms:app.StrefaPlanistyczna", bbox, kind="pog"
            )
        except Exception as exc:
            errors.append(f"POG WFS: {exc}")
            try:
                pog_features = fetch_wfs_features(
                    http, pog_svc["wfs"], "app.StrefaPlanistyczna", bbox, kind="pog"
                )
                errors.pop()
            except Exception as exc2:
                errors.append(f"POG WFS: {exc2}")
        try:
            ouz_features = fetch_wfs_features(
                http, pog_svc["wfs"], "ms:app.ObszarUzupelnieniaZabudowy", bbox, kind="ouz"
            )
        except Exception as exc:
            try:
                ouz_features = fetch_wfs_features(
                    http, pog_svc["wfs"], "app.ObszarUzupelnieniaZabudowy", bbox, kind="ouz"
                )
            except Exception as exc2:
                errors.append(f"OUZ WFS: {exc2 or exc}")
    else:
        errors.append("W EZiUDP nie ma gminnej usługi WFS planu ogólnego.")

    if mpzp_svc.get("wfs"):
        try:
            mpzp_features = fetch_wfs_features(http, mpzp_svc["wfs"], "lay63", bbox, kind="mpzp")
        except Exception as exc:
            errors.append(f"MPZP WFS: {exc}")
    else:
        errors.append("W EZiUDP nie ma gminnej usługi WFS MPZP.")

    if not pog_features and not mpzp_features:
        note = "Nie udało się pobrać wektorowego POG ani MPZP. " + " ".join(errors)
        payload = unavailable_zoning(note.strip())
        payload["gmina_teryt"] = gmina
        payload["errors"] = errors
        return payload

    result = split_parcel_by_zones(parcel, pog_features, mpzp_features, ouz_features)
    result["gmina_teryt"] = gmina
    result["source"] = {
        "pog_wfs": pog_svc.get("wfs"),
        "mpzp_wfs": mpzp_svc.get("wfs"),
        "pog_wms": pog_svc.get("wms"),
        "mpzp_wms": mpzp_svc.get("wms"),
    }
    result["errors"] = errors
    if errors:
        result["note"] = (result.get("note") or "") + " " + " ".join(errors)
    # Geometrie stref zostają w raporcie tylko jako uproszczone metadane — pełne
    # poligony są potrzebne przy klasyfikacji RCN w tej samej analizie.
    return result


def fetch_zoning_context(
    http: httpx.Client,
    parcel_geom: BaseGeometry,
    discovered: dict,
    *,
    radius_m: float,
) -> dict:
    """Pobiera strefy w większym promieniu, żeby sklasyfikować transakcje RCN."""
    parcel = _as_area(parcel_geom)
    minx, miny, maxx, maxy = parcel.bounds
    bbox = (minx - radius_m, miny - radius_m, maxx + radius_m, maxy + radius_m)
    pog_svc = discovered.get("pog") or {}
    mpzp_svc = discovered.get("mpzp") or {}
    pog_features: list[dict] = []
    mpzp_features: list[dict] = []
    ouz_features: list[dict] = []
    if pog_svc.get("wfs"):
        try:
            pog_features = fetch_wfs_features(
                http, pog_svc["wfs"], "ms:app.StrefaPlanistyczna", bbox, kind="pog"
            )
        except Exception:
            pog_features = []
        try:
            ouz_features = fetch_wfs_features(
                http, pog_svc["wfs"], "ms:app.ObszarUzupelnieniaZabudowy", bbox, kind="ouz"
            )
        except Exception:
            ouz_features = []
    if mpzp_svc.get("wfs"):
        try:
            mpzp_features = fetch_wfs_features(http, mpzp_svc["wfs"], "lay63", bbox, kind="mpzp")
        except Exception:
            mpzp_features = []
    return {"pog": pog_features, "ouz": ouz_features, "mpzp": mpzp_features}


def serializable_zoning(zoning: dict) -> dict:
    """Usuwa geometrie Shapely przed zapisem JSON. GeoJSON stref zostaje."""
    clean = dict(zoning)
    clean.pop("features", None)
    if not clean.get("zone_geojson"):
        clean["zone_geojson"] = empty_zone_geojson()
    return clean


def empty_zone_geojson() -> dict:
    return {"type": "FeatureCollection", "features": []}


def zone_geojson_wgs84(geoms: dict) -> dict:
    """Zamienia przecięcia działki (EPSG:2180) na zwarty GeoJSON w EPSG:4326."""
    features = []
    for key in ("building", "non_building", "road", "ouz"):
        geometry = geom_2180_to_wgs84_geojson(geoms.get(key))
        if geometry is None:
            continue
        meta = ZONE_GEOJSON_META[key]
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "class": meta["class"],
                    "label": meta["label"],
                },
                "geometry": geometry,
            }
        )
    return {"type": "FeatureCollection", "features": features}


def geom_2180_to_wgs84_geojson(geom: BaseGeometry | None) -> dict | None:
    polygonal = _as_polygonal(geom)
    if polygonal is None:
        return None
    try:
        if _vertex_count(polygonal) > ZONE_SIMPLIFY_VERTEX_LIMIT:
            simplified = polygonal.simplify(ZONE_SIMPLIFY_M, preserve_topology=True)
            polygonal = _as_polygonal(simplified) or polygonal
        wgs = transform(TO_4326.transform, polygonal)
    except Exception:
        log.info("Nie udało się zamienić geometrii strefy na EPSG:4326")
        return None
    if wgs is None or wgs.is_empty:
        return None
    mapped = json.loads(json.dumps(mapping(wgs)))
    return _round_geojson_coords(mapped, ZONE_GEOJSON_DECIMALS)


def _classify_parts(pog_parts: list[dict], mpzp_parts: list[dict], parcel_area: float) -> dict:
    """MPZP wygrywa tam, gdzie jest; resztę działki klasyfikuje POG."""
    covered = None
    zones = []
    building = agricultural = road = other = 0.0
    building_geoms = []
    agricultural_geoms = []
    road_geoms = []

    for item in mpzp_parts:
        area = item["area_m2"]
        kind = item["class"] or "other"
        zones.append(_zone_row(item, source="mpzp"))
        if kind == "building":
            building += area
            building_geoms.append(item["geom"])
        elif kind == "road":
            road += area
            road_geoms.append(item["geom"])
        elif kind == "agricultural":
            agricultural += area
            agricultural_geoms.append(item["geom"])
        else:
            other += area
        covered = item["geom"] if covered is None else covered.union(item["geom"])

    for item in pog_parts:
        geom = item["geom"]
        if covered is not None:
            geom = geom.difference(covered)
        if geom.is_empty:
            continue
        area = float(geom.area)
        if area < 0.5:
            continue
        kind = item["class"] or "other"
        row = _zone_row({**item, "geom": geom, "area_m2": round(area, 1), "pct": round(100 * area / parcel_area, 1)}, source="pog")
        # Jeśli MPZP już opisał ten fragment, nie dublujemy wiersza tej samej powierzchni.
        zones.append(row)
        if kind == "building":
            building += area
            building_geoms.append(geom)
        elif kind == "road":
            road += area
            road_geoms.append(geom)
        elif kind == "agricultural":
            agricultural += area
            agricultural_geoms.append(geom)
        else:
            other += area

    # Gdy nie ma POG, a MPZP pokrywa tylko część działki, reszta zostaje nieprzypisana.
    assigned = building + agricultural + road + other
    if assigned < parcel_area - 1:
        other += max(0.0, parcel_area - assigned)

    zones.sort(key=lambda item: item["area_m2"], reverse=True)
    return {
        "zones": zones,
        "building_m2": building,
        "agricultural_m2": agricultural,
        "road_m2": road,
        "other_m2": other,
        "building_geom": _union(building_geoms),
        "agricultural_geom": _union(agricultural_geoms),
        "road_geom": _union(road_geoms),
    }


def _zone_row(item: dict, *, source: str) -> dict:
    return _public_zone(item, source=source)


def _public_zone(item: dict, *, source: str) -> dict:
    return {
        "source": source,
        "code": item.get("code"),
        "symbol": item.get("symbol"),
        "description": item.get("description"),
        "class": item.get("class"),
        "class_label": _class_label(item.get("class")),
        "area_m2": item.get("area_m2"),
        "pct": item.get("pct"),
        "ouz_m2": item.get("ouz_m2"),
    }


def _class_label(kind: str | None) -> str:
    return {
        "building": "strefa budowlana",
        "agricultural": "strefa rolna / niebudowlana",
        "road": "droga",
        "other": "inna strefa",
    }.get(kind or "", "nieokreślona")


def _intersections(parcel: BaseGeometry, features: list[dict], *, kind: str) -> list[dict]:
    parts = []
    parcel_area = float(parcel.area) or 1.0
    for feature in features:
        geom = feature.get("geom")
        if geom is None or geom.is_empty:
            continue
        try:
            inter = parcel.intersection(geom)
        except Exception:
            continue
        if inter.is_empty:
            continue
        area = float(inter.area)
        if area < 0.5:
            continue
        parts.append(
            {
                **{k: v for k, v in feature.items() if k != "geom"},
                "geom": inter,
                "area_m2": round(area, 1),
                "pct": round(100.0 * area / parcel_area, 1),
                "kind": kind,
            }
        )
    parts.sort(key=lambda item: item["area_m2"], reverse=True)
    return parts


def _parse_feature(element: ET.Element, *, kind: str) -> dict | None:
    props = {}
    geoms = []
    for child in list(element):
        name = _local(child.tag)
        if name == "boundedBy":
            continue
        if name in {"msGeometry", "geometry", "geom"} or name.endswith("Geometry"):
            geoms.extend(_polygons_from(child))
        else:
            text = (child.text or "").strip()
            if text:
                props[name] = text
    if not geoms:
        geoms = _polygons_from(element)
    if not geoms:
        return None
    geom = unary_union(geoms)
    if geom.is_empty:
        return None
    if not geom.is_valid:
        geom = make_valid(geom)
    code, symbol, description, zone_class = _labels(props, kind)
    return {
        "geom": geom,
        "code": code,
        "symbol": symbol,
        "description": description,
        "class": zone_class,
        "props": props,
    }


def _labels(props: dict, kind: str) -> tuple[str | None, str | None, str | None, str | None]:
    if kind == "ouz":
        code = props.get("oznaczenie") or props.get("symbol") or "OUZ"
        return code, "OUZ", props.get("nazwa") or "obszar uzupełnienia zabudowy", None
    if kind == "mpzp":
        code = props.get("etykieta") or props.get("oznaczenie") or props.get("symbol")
        description = props.get("opis") or props.get("nazwa") or props.get("przeznaczenie")
        zone_class = _classify_mpzp(code, description)
        return code, code, description, zone_class
    symbol = (props.get("symbol") or "").upper() or None
    code = props.get("oznaczenie") or symbol
    description = (
        props.get("nazwa_title")
        or props.get("nazwa")
        or (POG_DESCRIPTIONS.get(symbol) if symbol else None)
        or props.get("opis")
    )
    zone_class = _classify_pog(symbol, description)
    return code, symbol, description, zone_class


def _classify_pog(symbol: str | None, description: str | None) -> str:
    token = (symbol or "").upper()
    if token in POG_BUILDING:
        return "building"
    if token in POG_ROAD:
        return "road"
    if token in POG_FARM or token in POG_OPEN:
        return "agricultural"
    text = _norm(description)
    if any(hint in text for hint in _ROAD_HINTS):
        return "road"
    if any(hint in text for hint in ("rolnic", "otwart", "zielen")):
        return "agricultural"
    if any(hint in text for hint in _BUILDING_HINTS):
        return "building"
    return "other"


def _classify_mpzp(code: str | None, description: str | None) -> str:
    blob = _norm(f"{code or ''} {description or ''}")
    if any(hint in blob for hint in _ROAD_HINTS) or re.search(r"\bkd[a-z]?\b", blob):
        return "road"
    if any(hint in blob for hint in ("roln", "upraw", "łąk", "lak", "las", "zielen")) and "zabudow" not in blob:
        return "agricultural"
    if any(hint in blob for hint in _BUILDING_HINTS) or re.search(r"\b(mn|mnr|mw|u|p)\b", blob):
        return "building"
    return "other"


def _polygons_from(element: ET.Element) -> list[Polygon]:
    polygons = []
    for poly in element.iter():
        if _local(poly.tag) not in {"Polygon", "Surface"}:
            continue
        rings = []
        for ring in poly.iter():
            if _local(ring.tag) not in {"LinearRing", "Ring"}:
                continue
            coords = None
            for node in ring.iter():
                if _local(node.tag) in {"coordinates", "posList"} and node.text:
                    coords = node.text
                    break
            if not coords:
                continue
            pts = _parse_coords(coords, poslist=_local(ring.tag) == "posList" and "," not in coords)
            if len(pts) >= 4:
                rings.append(pts)
        if not rings:
            continue
        try:
            polygon = Polygon(rings[0], rings[1:])
        except Exception:
            continue
        if not polygon.is_valid:
            polygon = make_valid(polygon)
        if polygon.is_empty:
            continue
        if isinstance(polygon, Polygon):
            polygons.append(polygon)
        elif isinstance(polygon, MultiPolygon):
            polygons.extend(list(polygon.geoms))
    return polygons


def _parse_coords(text: str, *, poslist: bool) -> list[tuple[float, float]]:
    raw = (text or "").strip()
    if not raw:
        return []
    if "," in raw:
        pts = []
        for pair in raw.replace("\n", " ").split():
            if "," not in pair:
                continue
            left, right = pair.split(",", 1)
            try:
                pts.append((float(left), float(right)))
            except ValueError:
                continue
        return pts
    nums = []
    for token in raw.split():
        try:
            nums.append(float(token))
        except ValueError:
            continue
    pts = [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
    if poslist:
        return pts
    return pts


def _as_area(geom: BaseGeometry) -> BaseGeometry:
    if geom is None or geom.is_empty:
        raise ValueError("Pusta geometria")
    if not geom.is_valid:
        geom = make_valid(geom)
    return geom


def _union(geoms: list[BaseGeometry]) -> BaseGeometry | None:
    valid = [g for g in geoms if g is not None and not g.is_empty]
    if not valid:
        return None
    merged = unary_union(valid)
    if merged.is_empty:
        return None
    return merged


def _split_note(split, building, agricultural, road, ouz, parcel_area) -> str:
    if not split:
        return (
            "Przecięcie z planem nie pokazuje mieszanego przeznaczenia budowlanego i niebudowlanego. "
            "To pomiar z geometrii WFS, nie wypis z urzędu."
        )
    return (
        f"Działka jest przecięta strefami: budowlana { _m2(building) }, "
        f"rolna/niebudowlana { _m2(agricultural) }, droga { _m2(road) }. "
        f"Obszar uzupełnienia zabudowy obejmuje { _m2(ouz) } "
        f"({round(100 * ouz / parcel_area, 1) if parcel_area else 0}%). "
        "To pomiar z geometrii gminnego WFS, nie wypis i nie decyzja o warunkach zabudowy."
    )


def _pog_note(pog_zones: list[dict], ouz_area: float, ouz_codes: list[str] | None = None) -> str:
    if not pog_zones and ouz_area <= 0:
        return "Gminna usługa planu ogólnego nie zwróciła strefy na tej działce."
    bits = []
    for item in pog_zones:
        bits.append(
            f"{item.get('code') or item.get('symbol')}: {item.get('description') or 'strefa'} "
            f"— {_m2(item.get('area_m2'))} ({item.get('pct')}%)"
        )
    text = "Plan ogólny (WFS gminy): " + ("; ".join(bits) if bits else "brak strefy POG na działce") + "."
    if ouz_area > 0:
        labels = ", ".join(ouz_codes or []) or "OUZ"
        text += f" OUZ ({labels}): {_m2(ouz_area)}."
    else:
        text += " Na działce nie widać obszaru uzupełnienia zabudowy w WFS."
    return text


def _mpzp_note(parts: list[dict], parcel_area: float) -> str:
    if not parts:
        return (
            "Gminny WFS MPZP nie pokazuje przeznaczenia na tej działce. "
            "To nie znaczy automatycznie, że planu nie ma — raster mógłby istnieć bez wektora."
        )
    bits = [
        f"{item.get('code') or 'MPZP'}: {item.get('description') or 'przeznaczenie'} "
        f"— {_m2(item.get('area_m2'))} ({item.get('pct')}%)"
        for item in parts
    ]
    covered = sum(item["area_m2"] for item in parts)
    rest = max(0.0, parcel_area - covered)
    text = "MPZP (WFS gminy): " + "; ".join(bits) + "."
    if rest > 1:
        text += f" Poza wektorowym MPZP zostaje {_m2(rest)}."
    return text


def _m2(value) -> str:
    if value is None:
        return "brak danych"
    return f"{int(round(float(value))):,}".replace(",", " ") + " m²"


def _norm(value: str | None) -> str:
    table = str.maketrans("ąćęłńóśźż", "acelnoszz")
    return (value or "").lower().translate(table)


def _local(tag: str) -> str:
    return tag.split("}")[-1]


def _as_polygonal(geom: BaseGeometry | None) -> BaseGeometry | None:
    if geom is None or geom.is_empty:
        return None
    if not geom.is_valid:
        geom = make_valid(geom)
    if geom is None or geom.is_empty:
        return None
    if isinstance(geom, (Polygon, MultiPolygon)):
        return geom if geom.area > 0.4 else None
    if geom.geom_type == "GeometryCollection":
        parts = []
        for part in geom.geoms:
            extracted = _as_polygonal(part)
            if extracted is None:
                continue
            if isinstance(extracted, MultiPolygon):
                parts.extend(list(extracted.geoms))
            else:
                parts.append(extracted)
        return _union(parts)
    return None


def _vertex_count(geom: BaseGeometry) -> int:
    if geom is None or geom.is_empty:
        return 0
    if isinstance(geom, Polygon):
        count = len(geom.exterior.coords)
        for ring in geom.interiors:
            count += len(ring.coords)
        return count
    if isinstance(geom, MultiPolygon):
        return sum(_vertex_count(part) for part in geom.geoms)
    return 0


def _round_geojson_coords(node, decimals: int):
    if isinstance(node, dict):
        rounded = dict(node)
        if "coordinates" in rounded:
            rounded["coordinates"] = _round_geojson_coords(rounded["coordinates"], decimals)
        if "geometries" in rounded:
            rounded["geometries"] = [_round_geojson_coords(item, decimals) for item in rounded["geometries"]]
        return rounded
    if isinstance(node, (list, tuple)):
        if node and isinstance(node[0], (int, float)):
            return [round(float(value), decimals) for value in node[:2]]
        return [_round_geojson_coords(child, decimals) for child in node]
    return node
