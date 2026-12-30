"""Odpytanie publicznych usług. Brak odpowiedzi zostaje brakiem danych."""

from __future__ import annotations

import json
import logging
import math
import re
import time
import unicodedata
from urllib.parse import quote
from xml.etree import ElementTree as ET

import httpx
from pyproj import Transformer
from shapely.geometry import LineString, Polygon, shape
from shapely.ops import transform

from app.config import (
    GDOS_WFS,
    HTTP_TIMEOUT,
    ISOK_WMS,
    KIEG_WMS,
    KIMPZP_WMS,
    KIUT_WMS,
    KOWR_WMS,
    OSM_MAP_URL,
    OVERPASS_ENDPOINTS,
    PLAN_OGOLNY_WMS,
    RCN_RADIUS_M,
    RCN_WFS,
    ULDK_URL,
    USER_AGENT,
)
from app.parsers import (
    gml_feature_hit,
    is_full_teryt,
    parse_kieg_html,
    parse_rcn_feature_collection,
    parse_uldk,
    row_to_parcel,
)

log = logging.getLogger(__name__)

ULDK_FIELDS = [
    "teryt",
    "parcel",
    "region",
    "commune",
    "county",
    "voivodeship",
    "geom_wkt",
]
ULDK_LIST_FIELDS = ["teryt", "parcel", "region", "commune", "county"]

TO_2180 = Transformer.from_crs(4326, 2180, always_xy=True)
TO_4326 = Transformer.from_crs(2180, 4326, always_xy=True)


def client() -> httpx.Client:
    return httpx.Client(
        timeout=HTTP_TIMEOUT,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
    )


def fetch_parcel(http: httpx.Client, *, query: str | None, lon: float | None, lat: float | None) -> dict:
    """Zwraca {'parcel': dict} albo {'candidates': [dict, ...]}."""
    if lon is not None and lat is not None:
        text = _uldk(
            http,
            {
                "request": "GetParcelByXY",
                "xy": f"{lon},{lat},4326",
                "result": ",".join(ULDK_FIELDS),
                "srid": "2180",
            },
        )
        parsed = parse_uldk(text, counted=False)
        if not parsed["ok"] or not parsed["rows"]:
            raise LookupError(parsed.get("error") or "Nie znaleziono działki w tym punkcie")
        return {"parcel": row_to_parcel(parsed["rows"][0], ULDK_FIELDS)}

    if not query or len(query.strip()) < 2:
        raise ValueError("Podaj identyfikator TERYT, nazwę obrębu i numer albo kliknij mapę.")
    query = query.strip()
    if is_full_teryt(query):
        return {"parcel": _parcel_by_id(http, query)}

    rows = _named_parcel_rows(http, query)
    if not rows:
        raise LookupError("Nie znaleziono działki")
    if len(rows) == 1:
        return {"parcel": _parcel_by_id(http, rows[0]["teryt"])}
    return {"candidates": [_candidate(row) for row in rows[:50]]}


def resolve_named_parcel(
    http: httpx.Client,
    *,
    obreb: str,
    number: str,
    gmina: str | None = None,
    county: str | None = None,
    teryt_prefix: str | None = None,
) -> dict | None:
    """Jedna działka z zapytania „obręb numer”, po dopasowaniu gminy. None, gdy wynik nie jest jeden."""
    query = f"{obreb} {number}".strip()
    rows = _uldk_rows(http, query)
    rows = _filter_parcel_rows(rows, gmina=gmina, county=county, teryt_prefix=teryt_prefix, obreb=obreb)
    if len(rows) != 1:
        return None
    return rows[0]


def _named_parcel_rows(http: httpx.Client, query: str) -> list[dict]:
    rows = _uldk_rows(http, query)
    parsed = _split_named_query(query)
    if rows:
        if parsed and parsed["gmina"]:
            filtered = _filter_parcel_rows(rows, gmina=parsed["gmina"], obreb=parsed["obreb"])
            return filtered or rows
        return rows
    if not parsed:
        return []
    # ULDK nie znajduje działki, gdy zapytanie zaczyna się od nazwy gminy.
    # Najpierw najdłuższy obręb, potem krótszy, np. „Łęg 325”.
    names = parsed["names"]
    for width in range(len(names), 0, -1):
        obreb = " ".join(names[-width:])
        gmina = " ".join(names[:-width]) or None
        found = _uldk_rows(http, f"{obreb} {parsed['number']}")
        found = _filter_parcel_rows(found, gmina=gmina, obreb=obreb)
        if found:
            return found
    return []


def _split_named_query(query: str) -> dict | None:
    parts = [part for part in re.split(r"\s+", query.strip()) if part]
    if len(parts) < 2 or not re.fullmatch(r"\d+(?:/\d+)?", parts[-1]):
        return None
    number = parts[-1]
    names = parts[:-1]
    # Ostatni człon przed numerem bywa obrębem, a wcześniejsze — gminą.
    # Dłuższy obręb, np. „Zakrzewska Wola”, jest sprawdzany dopiero gdy krótszy nic nie da.
    return {"gmina": " ".join(names[:-1]) or None, "obreb": names[-1], "number": number, "names": names}


def _uldk_rows(http: httpx.Client, query: str) -> list[dict]:
    text = _uldk(
        http,
        {
            "request": "GetParcelByIdOrNr",
            "id": query,
            "result": ",".join(ULDK_LIST_FIELDS),
            "srid": "2180",
        },
    )
    parsed = parse_uldk(text, counted=True)
    if not parsed["ok"]:
        return []
    return [row_to_parcel(row, ULDK_LIST_FIELDS) for row in parsed["rows"]]


def _filter_parcel_rows(
    rows: list[dict],
    *,
    gmina: str | None = None,
    county: str | None = None,
    teryt_prefix: str | None = None,
    obreb: str | None = None,
) -> list[dict]:
    filtered = list(rows)
    if obreb:
        needle = _place_key(obreb)
        matched = [row for row in filtered if _place_key(row.get("region")) == needle]
        if matched:
            filtered = matched
    if gmina:
        needle = _place_key(gmina)
        matched = [row for row in filtered if needle and needle in _place_key(row.get("commune"))]
        if matched:
            filtered = matched
        elif filtered and needle:
            return []
    if county:
        needle = _place_key(county)
        matched = [row for row in filtered if needle and needle in _place_key(row.get("county"))]
        if matched:
            filtered = matched
    if teryt_prefix:
        prefix = re.sub(r"\D", "", teryt_prefix)[:6]
        matched = [row for row in filtered if prefix and str(row.get("teryt") or "").startswith(prefix)]
        if matched:
            filtered = matched
    return filtered


def _place_key(value: str | None) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("ł", "l")
    for suffix in (" - obszar wiejski", " obszar wiejski", " - miasto", " miasto"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    return re.sub(r"[^a-z0-9]+", "", text)


def _candidate(row: dict) -> dict:
    return {
        "teryt": row["teryt"],
        "parcel_number": row.get("parcel") or "",
        "precinct": row.get("region") or "",
        "commune": row.get("commune") or "",
        "county": row.get("county") or "",
    }


def _parcel_by_id(http: httpx.Client, teryt: str) -> dict:
    text = _uldk(
        http,
        {
            "request": "GetParcelById",
            "id": teryt,
            "result": ",".join(ULDK_FIELDS),
            "srid": "2180",
        },
    )
    parsed = parse_uldk(text, counted=False)
    if not parsed["ok"] or not parsed["rows"]:
        raise LookupError(parsed.get("error") or f"Nie znaleziono działki {teryt}")
    return row_to_parcel(parsed["rows"][0], ULDK_FIELDS)


def _uldk(http: httpx.Client, params: dict) -> str:
    response = http.get(ULDK_URL, params=params, timeout=20)
    response.raise_for_status()
    response.encoding = "utf-8"
    return response.text


def wms_feature_info(
    http: httpx.Client,
    base: str,
    layers: str,
    bbox: tuple[float, float, float, float],
    srs: str,
    info_format: str = "text/html",
) -> str:
    minx, miny, maxx, maxy = bbox
    params = {
        "SERVICE": "WMS",
        "VERSION": "1.1.1",
        "REQUEST": "GetFeatureInfo",
        "LAYERS": layers,
        "QUERY_LAYERS": layers,
        "SRS": srs,
        "BBOX": f"{minx},{miny},{maxx},{maxy}",
        "WIDTH": "101",
        "HEIGHT": "101",
        "X": "50",
        "Y": "50",
        "INFO_FORMAT": info_format,
        "FEATURE_COUNT": "5",
    }
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            response = http.get(base, params=params, timeout=35)
            response.raise_for_status()
            response.encoding = "utf-8"
            return response.text
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < 500 or attempt == 2:
                raise
            last_exc = exc
    assert last_exc is not None
    raise last_exc


def box_2180(x: float, y: float, half: float = 30.0) -> tuple[float, float, float, float]:
    return (x - half, y - half, x + half, y + half)


def fetch_kieg(http: httpx.Client, x: float, y: float, teryt: str | None = None) -> dict:
    """KIEG przy równoległych zapytaniach czasem zwraca pustkę. Próbujemy trzy razy."""
    parsed = {"ok": False}
    for attempt in range(3):
        text = wms_feature_info(http, KIEG_WMS, "dzialki,kontury,uzytki", box_2180(x, y), "EPSG:2180")
        parsed = parse_kieg_html(text, teryt=teryt)
        if parsed["ok"]:
            parsed["error"] = None
            return parsed
        if attempt < 2:
            time.sleep(0.4)
    parsed["error"] = "KIEG nie zwróciło konturu ani powierzchni."
    return parsed


def fetch_mpzp(http: httpx.Client, x: float, y: float) -> str:
    return wms_feature_info(
        http,
        KIMPZP_WMS,
        "plany_granice,wektor-str",
        box_2180(x, y, 40),
        "EPSG:2180",
    )


def fetch_plan_ogolny(http: httpx.Client, x: float, y: float) -> tuple[str, str]:
    bbox = box_2180(x, y, 40)
    strefa = wms_feature_info(
        http,
        PLAN_OGOLNY_WMS,
        "strefaPlanistyczna",
        bbox,
        "EPSG:2180",
        "application/vnd.ogc.gml",
    )
    ouz = wms_feature_info(
        http,
        PLAN_OGOLNY_WMS,
        "obszarUzupelnieniaZabudowy",
        bbox,
        "EPSG:2180",
        "application/vnd.ogc.gml",
    )
    return strefa, ouz


def fetch_kiut(http: httpx.Client, x: float, y: float) -> str:
    return wms_feature_info(
        http,
        KIUT_WMS,
        "przewod_elektroenergetyczny,przewod_wodociagowy,przewod_gazowy,przewod_kanalizacyjny",
        box_2180(x, y, 8),
        "EPSG:2180",
        "application/vnd.ogc.gml",
    )


def fetch_kowr(http: httpx.Client, x: float, y: float) -> str:
    return wms_feature_info(
        http,
        KOWR_WMS,
        "dzialki",
        box_2180(x, y, 20),
        "EPSG:2180",
        "application/vnd.ogc.gml",
    )


def fetch_flood_points(http: httpx.Client, points: list[tuple[float, float]]) -> dict:
    """Punkty (lon, lat) na warstwie powodzi rzecznej ISOK."""
    hits = 0
    checked = 0
    errors = 0
    for lon, lat in points:
        half = 0.0008
        try:
            text = wms_feature_info(
                http,
                ISOK_WMS,
                "NZ.Fluvial",
                (lon - half, lat - half, lon + half, lat + half),
                "CRS:84",
                "application/vnd.ogc.gml",
            )
        except Exception as exc:
            errors += 1
            log.info("ISOK punkt niedostępny: %s", exc)
            continue
        checked += 1
        if "featureMember" in text:
            hits += 1
    if checked == 0:
        return {
            "value": None,
            "note": "Usługa ISOK (powódź rzeczna, warstwa NZ.Fluvial) nie odpowiedziała.",
        }
    if hits:
        return {
            "value": True,
            "note": (
                f"Co najmniej jeden z {checked} punktów na działce wpada w strefę powodzi rzecznej ISOK. "
                "To próbkowanie punktów, nie przecięcie całej geometrii ze strefą."
            ),
        }
    note = (
        f"Sprawdzono {checked} punktów na działce (środek i odcinek wzdłuż dłuższej osi) "
        "w warstwie ISOK „powódź rzeczna”. Żaden nie leży w strefie. "
        "Wąski pas strefy między punktami mógłby umknąć."
    )
    if errors:
        note += f" {errors} punktów nie udało się odpytać."
    return {"value": False, "note": note}


def fetch_natura(http: httpx.Client, parcel_4326) -> dict:
    minx, miny, maxx, maxy = parcel_4326.bounds
    bbox = f"{minx - 0.001},{miny - 0.001},{maxx + 0.001},{maxy + 0.001},EPSG:4326"
    names = []
    for typename in ("GDOS:SpecjalneObszaryOchrony", "GDOS:ObszarySpecjalnejOchrony"):
        try:
            response = http.get(
                GDOS_WFS,
                params={
                    "service": "WFS",
                    "version": "1.1.0",
                    "request": "GetFeature",
                    "typename": typename,
                    "outputFormat": "application/json",
                    "srsname": "EPSG:4326",
                    "bbox": bbox,
                    "maxFeatures": "8",
                },
                timeout=25,
            )
        except Exception as exc:
            return {
                "value": None,
                "note": f"Nie udało się połączyć z WFS GDOŚ ({exc}).",
            }
        if response.status_code == 403:
            return {
                "value": None,
                "note": (
                    "Usługa WFS GDOŚ (Natura 2000) odrzuca to zapytanie (HTTP 403). "
                    "Inna mapa nie jest podstawiana w to miejsce."
                ),
            }
        if response.status_code != 200:
            return {
                "value": None,
                "note": f"WFS GDOŚ zwróciło HTTP {response.status_code}.",
            }
        try:
            payload = response.json()
        except json.JSONDecodeError:
            return {"value": None, "note": "WFS GDOŚ nie zwróciło GeoJSON."}
        for feature in payload.get("features") or []:
            geometry = feature.get("geometry")
            if not geometry:
                continue
            zone = _lonlat_shape(geometry)
            if zone is not None and zone.intersects(parcel_4326):
                props = feature.get("properties") or {}
                label = props.get("nazwa") or props.get("kod") or typename
                names.append(str(label))
    if names:
        return {
            "value": True,
            "note": "Działka przecina obszar Natura 2000: " + ", ".join(names[:4]) + ".",
        }
    return {
        "value": False,
        "note": "WFS GDOŚ nie wykazuje przecięcia z obszarem siedliskowym ani ptasim Natura 2000.",
    }


def fetch_osm(http: httpx.Client, lat: float, lon: float) -> tuple[dict | None, str | None]:
    """Budynki, drogi i linie z mapy OSM. Overpass bywa pusty albo niedostępny."""
    last = "API mapy OSM nie odpowiedziało"
    for radius_m in (2100, 1100):
        try:
            response = http.get(
                OSM_MAP_URL,
                params={"bbox": _osm_bbox(lat, lon, radius_m)},
                timeout=50,
            )
        except Exception as exc:
            last = str(exc)
            continue
        body = response.content
        if response.status_code == 200 and (
            body.lstrip().startswith(b"<?xml") or b"<osm" in body[:800]
        ):
            payload = osm_xml_to_payload(body)
            payload["search_radius_m"] = radius_m
            return payload, None
        last = f"OSM HTTP {response.status_code}"
    overpass_payload, overpass_error = _fetch_overpass(http, lat, lon)
    if overpass_payload is not None:
        overpass_payload["search_radius_m"] = 900
        return overpass_payload, None
    if overpass_error:
        last = f"{last}; {overpass_error}"
    return None, last


def _osm_bbox(lat: float, lon: float, radius_m: float) -> str:
    dlat = radius_m / 111_320
    dlon = radius_m / (111_320 * max(0.2, math.cos(math.radians(lat))))
    return f"{lon - dlon:.6f},{lat - dlat:.6f},{lon + dlon:.6f},{lat + dlat:.6f}"


def osm_xml_to_payload(raw: bytes) -> dict:
    root = ET.fromstring(raw)
    nodes: dict[str, tuple[float, float]] = {}
    for node in root.findall("node"):
        node_id = node.get("id")
        if not node_id:
            continue
        nodes[node_id] = (float(node.get("lat")), float(node.get("lon")))
    elements = []
    for way in root.findall("way"):
        tags = {tag.get("k"): tag.get("v") for tag in way.findall("tag") if tag.get("k")}
        keep = "highway" in tags or "building" in tags or tags.get("power") in {"line", "minor_line", "cable"}
        if not keep:
            continue
        geometry = []
        for nd in way.findall("nd"):
            pair = nodes.get(nd.get("ref") or "")
            if pair:
                geometry.append({"lat": pair[0], "lon": pair[1]})
        if len(geometry) >= 2:
            elements.append({"type": "way", "tags": tags, "geometry": geometry})
    return {"elements": elements}


def _fetch_overpass(http: httpx.Client, lat: float, lon: float) -> tuple[dict | None, str | None]:
    query = f"""
[out:json][timeout:25];
(
  way["building"](around:450,{lat},{lon});
  way["highway"](around:900,{lat},{lon});
  way["power"~"^(line|minor_line|cable)$"](around:2000,{lat},{lon});
);
out tags geom;
""".strip()
    last = "brak serwera Overpass"
    for endpoint in OVERPASS_ENDPOINTS:
        try:
            response = http.post(endpoint, data={"data": query}, timeout=40)
        except Exception as exc:
            last = str(exc)
            continue
        body = response.text.lstrip()
        if response.status_code != 200 or not body.startswith("{"):
            last = f"{endpoint} HTTP {response.status_code}"
            continue
        payload = response.json()
        stamp = str((payload.get("osm3s") or {}).get("timestamp_osm_base") or "")
        if not stamp[:4].isdigit():
            last = f"{endpoint} nie ma aktualnej bazy OSM"
            continue
        return payload, None
    return None, last


def osm_to_metric(payload: dict) -> dict:
    roads = []
    buildings = []
    power = []
    for element in payload.get("elements") or []:
        raw = element.get("geometry") or []
        if len(raw) < 2:
            continue
        coords = [TO_2180.transform(point["lon"], point["lat"]) for point in raw]
        tags = element.get("tags") or {}
        if "building" in tags and len(coords) >= 3:
            ring = coords if coords[0] == coords[-1] else coords + [coords[0]]
            try:
                poly = Polygon(ring)
                if not poly.is_valid:
                    poly = poly.buffer(0)
                if not poly.is_empty:
                    buildings.append(poly)
            except Exception:
                continue
        if "highway" in tags:
            roads.append(
                {
                    "geom": LineString(coords),
                    "highway": tags.get("highway"),
                    "name": tags.get("name"),
                    "access": tags.get("access"),
                }
            )
        if tags.get("power") in {"line", "minor_line", "cable"}:
            power.append(LineString(coords))
    return {"roads": roads, "buildings": buildings, "power": power}


RCN_PAGE_SIZE = 100
RCN_MAX_PAGES = 20
RCN_FETCH_BUDGET_S = 90.0


def fetch_rcn(http: httpx.Client, parcel_geom) -> tuple[list[dict], str | None]:
    features, error, _meta = fetch_rcn_with_meta(http, parcel_geom)
    return features, error


def fetch_rcn_with_meta(http: httpx.Client, parcel_geom) -> tuple[list[dict], str | None, dict]:
    minx, miny, maxx, maxy = parcel_geom.bounds
    radius = RCN_RADIUS_M
    # Usługa podaje współrzędne jako (północ, wschód), nie (wschód, północ).
    bbox = (
        f"{miny - radius},{minx - radius},{maxy + radius},{maxx + radius},"
        "urn:ogc:def:crs:EPSG::2180"
    )
    url = (
        f"{RCN_WFS}?SERVICE=WFS&VERSION=2.0.0&REQUEST=GetFeature"
        f"&TYPENAMES=ms:dzialki&COUNT={RCN_PAGE_SIZE}&SRSNAME=urn:ogc:def:crs:EPSG::2180"
        f"&BBOX={quote(bbox, safe=',:')}"
    )
    features: list[dict] = []
    error = None
    pages = 0
    matched = None
    capped = False
    started = time.monotonic()
    for _ in range(RCN_MAX_PAGES):
        if time.monotonic() - started > RCN_FETCH_BUDGET_S:
            capped = True
            error = error or "Przekroczono czas pobierania RCN."
            break
        try:
            response = http.get(url, timeout=45)
            response.raise_for_status()
        except Exception as exc:
            error = str(exc)
            capped = bool(features)
            break
        pages += 1
        if matched is None:
            matched = _rcn_number_matched(response.text)
        batch, nxt = parse_rcn_feature_collection(response.text)
        features.extend(batch)
        if not nxt or not batch:
            break
        url = nxt
    else:
        capped = True
    if matched is not None and len(features) < matched:
        capped = True
    meta = {
        "records": len(features),
        "pages": pages,
        "matched": matched,
        "capped": capped,
        "page_size": RCN_PAGE_SIZE,
        "max_pages": RCN_MAX_PAGES,
    }
    if not features and error:
        return [], error, meta
    return features, error, meta


def _rcn_number_matched(xml: str) -> int | None:
    match = re.search(r'numberMatched="(\d+)"', xml or "")
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def to_geojson(geom_2180, properties: dict) -> dict:
    geom_4326 = transform(TO_4326.transform, geom_2180)
    return {
        "type": "Feature",
        "geometry": json.loads(json.dumps(_mapping(geom_4326))),
        "properties": properties,
    }


def centroid_wgs(geom_2180) -> tuple[float, float]:
    point = transform(TO_4326.transform, geom_2180.centroid)
    return float(point.x), float(point.y)


def sample_lonlat(geom_4326) -> list[tuple[float, float]]:
    minx, miny, maxx, maxy = geom_4326.bounds
    cx = float(geom_4326.centroid.x)
    cy = float(geom_4326.centroid.y)
    points = [(cx, cy)]
    if (maxy - miny) >= (maxx - minx):
        for fraction in (0.12, 0.35, 0.65, 0.88):
            points.append((cx, miny + (maxy - miny) * fraction))
    else:
        for fraction in (0.12, 0.35, 0.65, 0.88):
            points.append((minx + (maxx - minx) * fraction, cy))
    return points


def _mapping(geom) -> dict:
    from shapely.geometry import mapping

    return mapping(geom)


def _lonlat_shape(geometry: dict):
    geom = shape(geometry)
    coords = _first_coord(geometry)
    if coords and abs(coords[0]) > 40 and abs(coords[1]) < 40:
        geom = transform(lambda x, y, z=None: (y, x), geom)
    return geom


def _first_coord(geometry: dict):
    coords = geometry.get("coordinates")
    while isinstance(coords, list) and coords and isinstance(coords[0], list):
        coords = coords[0]
    if isinstance(coords, list) and len(coords) >= 2 and not isinstance(coords[0], list):
        return coords
    return None


def kiut_note(xml: str | None) -> dict:
    if xml is None:
        return {
            "dist_to_water_m": None,
            "kiut_at_point": None,
            "note": "Usługa KIUT nie odpowiedziała. Odległości do sieci nie są liczone.",
        }
    hit = gml_feature_hit(xml)
    if hit is None and "Exception" in (xml or ""):
        return {
            "dist_to_water_m": None,
            "kiut_at_point": None,
            "note": "KIUT zgłosiło błąd. Odległość do wodociągu i energetyki: brak danych.",
        }
    if hit:
        return {
            "dist_to_water_m": None,
            "kiut_at_point": True,
            "note": (
                "W punkcie środkowym KIUT wskazuje obiekt uzbrojenia. "
                "Usługa nie oddaje geometrii sieci, więc odległości w metrach nie są liczone."
            ),
        }
    return {
        "dist_to_water_m": None,
        "kiut_at_point": False,
        "note": (
            "W punkcie środkowym KIUT nie ma przewodu elektroenergetycznego, wodociągowego, "
            "gazowego ani kanalizacyjnego. To nie jest odległość do najbliższej sieci — "
            "tej geometrii usługa zbiorcza nie udostępnia."
        ),
    }
