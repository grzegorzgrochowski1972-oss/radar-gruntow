"""Położenie i okolica z OpenStreetMap. Brak odpowiedzi nie psuje analizy."""

from __future__ import annotations

import logging
import math
import time
import xml.etree.ElementTree as ET

import httpx
from pyproj import Transformer
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points, transform, unary_union

from app.config import OSM_MAP_URL, OVERPASS_ENDPOINTS, USER_AGENT

log = logging.getLogger(__name__)

TO_2180 = Transformer.from_crs(4326, 2180, always_xy=True)
TO_4326 = Transformer.from_crs(2180, 4326, always_xy=True)
CACHE_TTL_S = 6 * 3600
_CACHE: dict[str, tuple[float, dict]] = {}

OVERPASS_UA = "RadarGruntow/0.1 (https://radargruntow.pl; kontakt: kontakt@radargruntow.pl)"
OVERPASS_TIMEOUT = httpx.Timeout(connect=8.0, read=28.0, write=20.0, pool=8.0)
OVERPASS_DEADLINE_S = 36.0
TOUCH_M = 15.0

DRIVE_KINDS = {"expressway", "town", "shop", "school", "clinic", "pharmacy", "rail"}
WALK_KINDS = {"bus_stop"}

KIND_LABELS = {
    "expressway": "Wjazd na drogę ekspresową",
    "national_road": "Droga krajowa",
    "regional_road": "Droga wojewódzka",
    "bus_stop": "Przystanek autobusowy",
    "rail": "Kolej",
    "shop": "Sklep",
    "school": "Szkoła",
    "kindergarten": "Przedszkole",
    "clinic": "Przychodnia",
    "pharmacy": "Apteka",
    "settlement": "Zabudowa",
    "town": "Miasto",
    "forest": "Las",
    "water": "Woda",
    "park": "Teren zielony",
}

FALLBACK_NAMES = {
    "expressway": "droga ekspresowa",
    "national_road": "droga krajowa",
    "regional_road": "droga wojewódzka",
    "bus_stop": "przystanek autobusowy",
    "rail": "stacja kolejowa",
    "shop": "sklep",
    "school": "szkoła",
    "kindergarten": "przedszkole",
    "clinic": "przychodnia",
    "pharmacy": "apteka",
    "settlement": "najbliższe zabudowania",
    "town": "miasto",
    "forest": "kompleks leśny",
    "water": "zbiornik wodny",
    "park": "teren zielony",
}


def analyze_surroundings(http: httpx.Client, parcel: BaseGeometry, lat: float, lon: float) -> dict:
    empty = _empty()
    if parcel is None or parcel.is_empty:
        return empty
    key = f"{lat:.4f},{lon:.4f}"
    cached = _CACHE.get(key)
    if cached and time.time() - cached[0] < CACHE_TTL_S and cached[1].get("elements") and not cached[1].get("partial"):
        payload = cached[1]
    else:
        payload = _fetch(lat, lon)
        if payload is None or not payload.get("elements"):
            return empty
        if not payload.get("partial"):
            _CACHE[key] = (time.time(), payload)
    try:
        summary = summarize_surroundings(payload, parcel)
    except Exception as exc:
        log.warning("Okolica OSM pominięta: %s", exc)
        return empty
    if payload.get("partial"):
        summary["partial"] = True
        summary["note"] = (
            "Okolica z OpenStreetMap jest częściowa: część obiektów nie została pobrana. "
            "Odległości podano w linii prostej od obrysu działki do obiektu, nie wzdłuż drogi."
        )
    if not summary.get("items") and not summary.get("heritage"):
        log.warning("Okolica OSM bez obiektów dla %.4f,%.4f", lat, lon)
    return summary


def refresh_surroundings(report: dict) -> dict:
    """Ponawia pobranie okolicy, gdy zapisana analiza nie ma danych OSM."""
    current = report.get("surroundings") or {}
    if current.get("available") and not _incomplete_surroundings(current) and (current.get("items") or current.get("heritage")):
        return report
    try:
        from app.parcel_map import TO_2180 as MAP_TO_2180
        from app.parcel_map import _parcel_geometry

        geom_4326 = _parcel_geometry(report)
        if geom_4326 is None:
            return report
        parcel = transform(MAP_TO_2180.transform, geom_4326)
        lon, lat = geom_4326.centroid.x, geom_4326.centroid.y
        with httpx.Client(timeout=OVERPASS_TIMEOUT, follow_redirects=True) as http:
            surroundings = analyze_surroundings(http, parcel, lat, lon)
        if not surroundings.get("available"):
            return report
        updated = dict(report)
        updated["surroundings"] = surroundings
        sources = []
        for source in updated.get("sources") or []:
            item = dict(source)
            if item.get("id") == "surroundings":
                item["status"] = "częściowy" if surroundings.get("partial") else "ok"
            sources.append(item)
        if sources:
            updated["sources"] = sources
        teryt = updated.get("teryt")
        if teryt:
            try:
                from app.db import update_parcel_report

                update_parcel_report(teryt, updated)
            except Exception as exc:
                log.info("Nie zapisano ponowionej okolicy: %s", exc)
        return updated
    except Exception as exc:
        log.warning("Ponowienie okolicy nie powiodło się: %s", exc)
        return report


def summarize_surroundings(payload: dict, parcel: BaseGeometry) -> dict:
    elements = payload.get("elements") or []
    places = _places(elements)
    express_ways = []
    junctions = []
    narrow_rails = []
    standard_rails = []
    found: dict[str, dict] = {}
    heritage = []
    shops_2km = 0
    schools_2km = 0
    busy_distance = None
    bus_distance = None

    parsed = []
    for element in elements:
        tags = element.get("tags") or {}
        geom = _geom_2180(element)
        if geom is None or geom.is_empty:
            continue
        parsed.append((element, tags, geom))
        if tags.get("highway") in {"motorway", "motorway_link", "trunk", "trunk_link"}:
            express_ways.append((tags, geom))
        if tags.get("railway") == "narrow_gauge" or str(tags.get("gauge") or "") in {"750", "785", "1000"}:
            narrow_rails.append(geom)
        elif tags.get("railway") == "rail":
            standard_rails.append(geom)

    for element, tags, geom in parsed:
        kind = _kind(tags)
        if kind is None:
            continue
        distance = float(parcel.distance(geom))
        marker = _marker_point(parcel, geom)
        if kind == "expressway" and tags.get("highway") != "motorway_junction":
            continue
        if tags.get("highway") == "motorway_junction":
            junctions.append((tags, geom, distance, marker))
            continue
        if kind in {"shop"} and distance <= 2000:
            shops_2km += 1
        if kind == "school" and distance <= 2000:
            schools_2km += 1
        if kind == "bus_stop":
            bus_distance = distance if bus_distance is None else min(bus_distance, distance)
        if kind in {"national_road", "regional_road", "expressway"}:
            busy_distance = distance if busy_distance is None else min(busy_distance, distance)
        if kind == "rail" and not _standard_station(tags, geom, standard_rails, narrow_rails):
            continue
        heritage_name = (tags.get("name") or "").strip()
        if (tags.get("historic") or tags.get("heritage")) and heritage_name and distance <= 3000:
            heritage.append(_item("heritage", heritage_name, distance, marker, "Zabytek"))
        if kind == "heritage":
            continue
        if kind == "settlement" and (tags.get("historic") or tags.get("heritage") or tags.get("tourism")):
            continue
        name = _feature_name(kind, tags, places, marker)
        current = found.get(kind)
        if current is None or distance < current["distance_m"]:
            found[kind] = _item(kind, name, distance, marker, KIND_LABELS.get(kind, kind))

    express = _express_item(junctions, express_ways, parcel, places)
    if express:
        found["expressway"] = express
        busy_distance = express["distance_m"] if busy_distance is None else min(busy_distance, express["distance_m"])
    elif express_ways:
        ranked = sorted(
            express_ways,
            key=lambda item: (
                0 if _road_ref(item[0], "expressway") else 1,
                parcel.distance(item[1]),
            ),
        )
        tags, geom = ranked[0]
        distance = float(parcel.distance(geom))
        marker = _marker_point(parcel, geom)
        ref = _road_ref(tags, "expressway") or "droga ekspresowa"
        found["expressway"] = _item("expressway", ref, distance, marker, KIND_LABELS["expressway"])
        busy_distance = distance if busy_distance is None else min(busy_distance, distance)

    if "settlement" in found:
        village = _nearest_place_name(places, parcel, {"village", "hamlet", "suburb"})
        settlement = found["settlement"]
        if settlement["name"] in {FALLBACK_NAMES["settlement"], "najbliższe zabudowania"} and village:
            settlement["name"] = f"najbliższe zabudowania (miejscowość {village})"

    heritage.sort(key=lambda item: item["distance_m"])
    items = [
        found[key]
        for key in (
            "expressway",
            "national_road",
            "regional_road",
            "bus_stop",
            "rail",
            "shop",
            "school",
            "kindergarten",
            "clinic",
            "pharmacy",
            "settlement",
            "town",
            "forest",
            "water",
            "park",
        )
        if key in found
    ]
    character = _character(busy_distance, shops_2km, schools_2km, bus_distance)
    return {
        "available": True,
        "note": "Odległości podano w linii prostej od obrysu działki do obiektu, nie wzdłuż drogi.",
        "distance_note": "Odległości są w linii prostej od obrysu działki.",
        "items": items,
        "heritage": heritage[:5],
        "character": character,
        "services_within_2km": shops_2km + schools_2km,
        "source": "OpenStreetMap contributors, ODbL",
    }


def render_surroundings_map(report: dict) -> bytes | None:
    """Mapka okolicy: działka w środku, numerowane znaczniki, skala i północ."""
    surroundings = report.get("surroundings") or {}
    if not surroundings.get("available"):
        return None
    try:
        from io import BytesIO

        from PIL import Image, ImageDraw

        from app.parcel_map import TO_2180 as MAP_TO_2180
        from app.parcel_map import _font, _parcel_geometry

        geom_4326 = _parcel_geometry(report)
        if geom_4326 is None:
            return None
        parcel = transform(MAP_TO_2180.transform, geom_4326)
        markers = []
        for item in (surroundings.get("items") or []) + (surroundings.get("heritage") or []):
            if item.get("x") is None or item.get("y") is None:
                continue
            markers.append(item)
        if not markers:
            return None

        cx, cy = parcel.centroid.x, parcel.centroid.y
        span = 800.0
        for item in markers:
            reach = max(abs(item["x"] - cx), abs(item["y"] - cy))
            if reach <= 2000:
                span = max(span, reach + 220)
        span = min(max(span, 800.0), 2200.0)
        minx, maxx = cx - span, cx + span
        miny, maxy = cy - span, cy + span

        width, height = 860, 560
        shown_n = min(len(markers), 18)
        legend_h = 32 + 20 * ((shown_n + 1) // 2)
        image = Image.new("RGB", (width, height + legend_h), (236, 240, 234))
        draw = ImageDraw.Draw(image)
        tiled = _paste_osm_tiles(image, minx, miny, maxx, maxy, width, height)
        if not tiled:
            draw.rectangle((0, 0, width, height), fill=(236, 240, 234))

        def project(x, y):
            px = (x - minx) / max(maxx - minx, 1) * (width - 24) + 12
            py = (maxy - y) / max(maxy - miny, 1) * (height - 24) + 12
            return px, py

        geoms = parcel.geoms if parcel.geom_type == "MultiPolygon" else [parcel]
        for geom in geoms:
            ring = [project(x, y) for x, y in geom.exterior.coords]
            draw.polygon(ring, outline=(180, 0, 140), fill=(230, 210, 225))
            draw.line(ring + [ring[0]], fill=(180, 0, 140), width=4)

        font = _font(15, bold=True)
        small = _font(13)
        shown = []
        placed = []
        for index, item in enumerate(markers[:18], start=1):
            px, py = project(item["x"], item["y"])
            if not (8 <= px <= width - 8 and 8 <= py <= height - 8):
                shown.append((index, item, False))
                continue
            px, py = _spread_marker(px, py, placed, width, height)
            placed.append((px, py))
            draw.ellipse((px - 11, py - 11, px + 11, py + 11), fill=(20, 70, 110), outline=(255, 255, 255))
            label = str(index)
            bbox = draw.textbbox((0, 0), label, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            draw.text((px - tw / 2, py - th / 2 - 1), label, font=font, fill=(255, 255, 255))
            shown.append((index, item, True))

        _draw_north(draw, width)
        _draw_scale(draw, maxx - minx, width, height, small)
        draw.rectangle((0, height, width, height + legend_h), fill=(255, 255, 255))
        draw.text((12, height + 6), "Legenda  ·  © OpenStreetMap contributors", font=small, fill=(40, 50, 50))
        col_w = width // 2
        for i, (index, item, visible) in enumerate(shown):
            col = i % 2
            row = i // 2
            outside = "" if visible else " (poza kadrem)"
            text = f"{index}. {item.get('label') or item.get('name') or 'obiekt'}{outside}"
            draw.text((12 + col * col_w, height + 26 + row * 20), text, font=small, fill=(20, 30, 40))

        buf = BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()
    except Exception as exc:
        log.info("Mapka okolicy pominięta: %s", exc)
        return None


def format_distance_m(distance_m, *, adjacent: bool = False) -> str:
    if adjacent:
        return "przylega do działki"
    if distance_m is None:
        return "brak danych"
    metres = float(distance_m)
    if round(metres) <= 0:
        return "0 m"
    if metres >= 1000:
        km = metres / 1000
        text = f"{km:.1f}".replace(".", ",").replace(",0", "")
        return f"{text} km"
    rounded = int(round(metres))
    grouped = f"{rounded:,}".replace(",", " ")
    return f"{grouped} m"


def _empty() -> dict:
    return {
        "available": False,
        "note": "Danych o okolicy z OpenStreetMap nie pobrano.",
        "distance_note": "Odległości są w linii prostej od obrysu działki.",
        "items": [],
        "heritage": [],
        "character": None,
    }


def _fetch(lat: float, lon: float) -> dict | None:
    headers = {
        "User-Agent": OVERPASS_UA or USER_AGENT,
        "Accept": "application/json",
    }
    merged = []
    partial = False
    last = "brak serwera Overpass"
    transport = httpx.HTTPTransport(local_address="0.0.0.0", retries=1)
    with httpx.Client(timeout=OVERPASS_TIMEOUT, follow_redirects=True, transport=transport, headers=headers) as client:
        for name, query, expect_ways in _queries(lat, lon):
            payload, error = _fetch_query(client, query, expect_ways)
            if payload is None:
                partial = True
                last = error or last
                log.warning("Overpass okolicy, część %s, niepobrana: %s", name, last)
                continue
            merged.extend(payload.get("elements") or [])
            log.info("Okolica OSM, część %s: %s obiektów", name, len(payload.get("elements") or []))
    if merged and not partial:
        return {"elements": merged, "partial": False}
    if merged:
        return {"elements": merged, "partial": True}
    fallback = _fetch_osm_map(lat, lon)
    if fallback and fallback.get("elements"):
        fallback["partial"] = True
        log.info("Okolica OSM pobrana z API mapy OSM (%s obiektów)", len(fallback["elements"]))
        return fallback
    log.warning("Okolica OSM niepobrana: %s", last)
    return None


def _queries(lat: float, lon: float) -> list[tuple[str, str, bool]]:
    roads = f"""
[out:json][timeout:25][maxsize:64000000];
(
  node["highway"="motorway_junction"](around:12000,{lat},{lon});
  way["highway"~"^(motorway|trunk)$"](around:12000,{lat},{lon});
  way["highway"="primary"](around:8000,{lat},{lon});
  way["highway"="secondary"](around:6000,{lat},{lon});
);
out geom;
""".strip()
    services = f"""
[out:json][timeout:25][maxsize:32000000];
(
  node["highway"="bus_stop"](around:5000,{lat},{lon});
  node["railway"~"^(station|halt)$"](around:18000,{lat},{lon});
  node["place"~"^(city|town|village|hamlet|suburb)$"](around:25000,{lat},{lon});
  nwr["shop"~"^(supermarket|convenience|mall)$"](around:6000,{lat},{lon});
  nwr["amenity"~"^(school|kindergarten|clinic|doctors|pharmacy)$"](around:6000,{lat},{lon});
);
out center;
(
  way["railway"="rail"](around:18000,{lat},{lon});
  way["railway"="narrow_gauge"](around:18000,{lat},{lon});
);
out geom;
""".strip()
    land = f"""
[out:json][timeout:25][maxsize:64000000];
(
  way["building"](around:700,{lat},{lon});
  way["landuse"="residential"](around:2500,{lat},{lon});
  way["landuse"="forest"](around:3000,{lat},{lon});
  way["natural"="wood"](around:3000,{lat},{lon});
  way["natural"="water"](around:3000,{lat},{lon});
  way["leisure"~"^(park|nature_reserve)$"](around:3000,{lat},{lon});
  node["historic"](around:3000,{lat},{lon});
  way["historic"](around:3000,{lat},{lon});
);
out geom;
""".strip()
    return [("drogi", roads, True), ("usługi", services, False), ("tereny", land, True)]


def _fetch_query(client: httpx.Client, query: str, expect_ways: bool) -> tuple[dict | None, str | None]:
    last = "brak serwera Overpass"
    for attempt in range(3):
        if attempt:
            time.sleep(attempt)
        for endpoint in OVERPASS_ENDPOINTS:
            try:
                response = _post_overpass(client, endpoint, query)
            except Exception as exc:
                last = f"{endpoint}: {exc}"
                log.warning("Overpass okolicy niedostępny (%s): %s", endpoint, exc)
                continue
            body = (response.text or "").lstrip()
            if response.status_code != 200 or not body.startswith("{"):
                last = f"{endpoint} HTTP {response.status_code}"
                log.warning("Overpass okolicy HTTP %s z %s", response.status_code, endpoint)
                continue
            try:
                payload = response.json()
            except Exception as exc:
                last = f"{endpoint} JSON: {exc}"
                log.warning("Overpass okolicy nieczytelna odpowiedź z %s: %s", endpoint, exc)
                continue
            problem = _payload_problem(payload, expect_ways)
            if problem:
                last = f"{endpoint}: {problem}"
                log.warning("Overpass okolicy odrzucony (%s): %s", endpoint, problem)
                continue
            return payload, None
    return None, last


def _payload_problem(payload: dict, expect_ways: bool) -> str | None:
    if not isinstance(payload, dict):
        return "odpowiedź nie jest obiektem"
    remark = str(payload.get("remark") or "").lower()
    if remark and any(word in remark for word in ("timeout", "runtime error", "out of memory", "maxsize", "error")):
        return f"remark: {payload.get('remark')}"
    elements = payload.get("elements")
    if not isinstance(elements, list) or not elements:
        return "brak obiektów"
    if expect_ways and not any(item.get("type") in {"way", "relation"} for item in elements if isinstance(item, dict)):
        return "brak linii i obszarów"
    return None


def _incomplete_surroundings(data: dict) -> bool:
    if data.get("partial"):
        return True
    kinds = {item.get("kind") for item in data.get("items") or []}
    return not ({"expressway", "national_road", "regional_road", "forest", "settlement", "water", "park"} & kinds)


def _post_overpass(client: httpx.Client, endpoint: str, query: str) -> httpx.Response:
    """Czyta odpowiedź z twardym limitem czasu, także gdy serwer wysyła dane wolno."""
    deadline = time.time() + OVERPASS_DEADLINE_S
    with client.stream("POST", endpoint, data={"data": query}) as response:
        chunks = []
        for chunk in response.iter_bytes():
            if time.time() > deadline:
                raise TimeoutError(f"przekroczono {int(OVERPASS_DEADLINE_S)} s")
            chunks.append(chunk)
        body = b"".join(chunks)
        headers = {
            key: value
            for key, value in response.headers.items()
            if key.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
        }
        return httpx.Response(
            status_code=response.status_code,
            headers=headers,
            content=body,
            request=response.request,
        )


def _fetch_osm_map(lat: float, lon: float) -> dict | None:
    dlat = 2500 / 111_320
    dlon = 2500 / (111_320 * max(0.2, math.cos(math.radians(lat))))
    bbox = f"{lon - dlon:.6f},{lat - dlat:.6f},{lon + dlon:.6f},{lat + dlat:.6f}"
    headers = {"User-Agent": OVERPASS_UA or USER_AGENT}
    try:
        transport = httpx.HTTPTransport(local_address="0.0.0.0", retries=1)
        with httpx.Client(timeout=OVERPASS_TIMEOUT, follow_redirects=True, transport=transport, headers=headers) as client:
            response = client.get(OSM_MAP_URL, params={"bbox": bbox})
        if response.status_code != 200:
            log.warning("API mapy OSM okolicy HTTP %s", response.status_code)
            return None
        return _osm_xml_payload(response.content)
    except Exception as exc:
        log.warning("API mapy OSM okolicy niedostępne: %s", exc)
        return None


def _osm_xml_payload(raw: bytes) -> dict:
    root = ET.fromstring(raw)
    nodes: dict[str, tuple[float, float]] = {}
    elements = []
    for node in root.findall("node"):
        node_id = node.get("id")
        if not node_id:
            continue
        lat = float(node.get("lat"))
        lon = float(node.get("lon"))
        nodes[node_id] = (lat, lon)
        tags = {tag.get("k"): tag.get("v") for tag in node.findall("tag") if tag.get("k")}
        if tags:
            elements.append({"type": "node", "id": node_id, "lat": lat, "lon": lon, "tags": tags})
    for way in root.findall("way"):
        tags = {tag.get("k"): tag.get("v") for tag in way.findall("tag") if tag.get("k")}
        if not tags:
            continue
        geometry = []
        for nd in way.findall("nd"):
            pair = nodes.get(nd.get("ref") or "")
            if pair:
                geometry.append({"lat": pair[0], "lon": pair[1]})
        if len(geometry) >= 2:
            elements.append({"type": "way", "tags": tags, "geometry": geometry})
    return {"elements": elements}


def _kind(tags: dict) -> str | None:
    highway = tags.get("highway")
    ref = str(tags.get("ref") or "")
    railway = tags.get("railway")
    if highway == "motorway_junction":
        return "expressway"
    if highway in {"motorway", "motorway_link", "trunk", "trunk_link"}:
        return "expressway"
    if highway == "primary" or ref.upper().startswith("DK"):
        return "national_road"
    if highway == "secondary" or ref.upper().startswith("DW"):
        return "regional_road"
    if highway == "bus_stop" or (tags.get("public_transport") == "platform" and tags.get("bus") == "yes"):
        return "bus_stop"
    if railway in {"station", "halt"} or (tags.get("public_transport") == "station" and tags.get("train") == "yes"):
        return "rail"
    if tags.get("shop") in {"supermarket", "convenience", "mall"}:
        return "shop"
    if tags.get("amenity") == "school":
        return "school"
    if tags.get("amenity") == "kindergarten":
        return "kindergarten"
    if tags.get("amenity") in {"clinic", "doctors"}:
        return "clinic"
    if tags.get("amenity") == "pharmacy":
        return "pharmacy"
    if tags.get("building") or tags.get("landuse") == "residential":
        return "settlement"
    if tags.get("place") in {"city", "town"}:
        return "town"
    if tags.get("landuse") == "forest" or tags.get("natural") == "wood":
        return "forest"
    if tags.get("natural") == "water" or tags.get("waterway"):
        return "water"
    if tags.get("leisure") in {"park", "nature_reserve"}:
        return "park"
    if tags.get("historic") or tags.get("heritage"):
        return "heritage"
    return None


def _feature_name(kind: str, tags: dict, places: list[dict], marker: Point) -> str:
    if kind in {"national_road", "regional_road", "expressway"}:
        ref = _road_ref(tags, kind)
        road_name = (tags.get("name") or "").strip()
        if ref and road_name and road_name.upper() not in {ref.upper(), ref.replace(" ", "").upper()}:
            return f"{ref} ({road_name})"
        if ref:
            return ref
    name = (tags.get("name") or "").strip()
    if name:
        return name
    if kind == "settlement":
        village = _nearest_place_name(places, marker, {"village", "hamlet", "suburb", "town"})
        if village:
            return f"najbliższe zabudowania (miejscowość {village})"
        return "najbliższe zabudowania"
    if tags.get("ref") and kind not in {"forest", "water", "settlement"}:
        return str(tags["ref"])
    return FALLBACK_NAMES.get(kind, "obiekt")


def _road_ref(tags: dict, kind: str) -> str:
    if tags.get("highway") == "motorway_junction":
        return ""
    raw = str(tags.get("ref") or "").strip()
    highway = tags.get("highway")
    compact = raw.upper().replace(" ", "")
    if compact.startswith("DK") and compact[2:].isdigit():
        return f"DK{compact[2:]}"
    if compact.startswith("DW") and compact[2:].isdigit():
        return f"DW {compact[2:]}"
    if compact[:1] in {"S", "A"} and compact[1:].isdigit():
        return compact
    if raw.isdigit():
        if kind == "national_road" or highway == "primary":
            return f"DK{raw}"
        if kind == "regional_road" or highway == "secondary":
            return f"DW {raw}"
        if kind == "expressway":
            return raw
    return raw


def _express_item(junctions, express_ways, parcel: BaseGeometry, places: list[dict]) -> dict | None:
    if not junctions:
        return None
    best = None
    for tags, geom, distance, marker in junctions:
        ref = _junction_ref(tags, geom, express_ways)
        if not ref:
            continue
        junction_name = (tags.get("name") or "").strip()
        if not junction_name:
            junction_name = _nearest_place_name(places, marker, {"village", "town", "city", "suburb", "hamlet"}) or ""
        title = f"{ref}, węzeł {junction_name}" if junction_name else f"{ref}, węzeł"
        item = _item("expressway", title, distance, marker, KIND_LABELS["expressway"])
        if best is None or distance < best["distance_m"]:
            best = item
        elif junction_name and best["name"].endswith("węzeł") and distance <= best["distance_m"] + 400:
            best = item
    return best


def _junction_ref(tags: dict, geom: BaseGeometry, express_ways) -> str:
    raw = _road_ref(tags, "expressway")
    if raw:
        return raw
    nearest = None
    nearest_d = None
    for way_tags, way_geom in express_ways:
        dist = float(geom.distance(way_geom))
        if nearest_d is None or dist < nearest_d:
            nearest_d = dist
            nearest = way_tags
    named = None
    named_d = None
    for way_tags, way_geom in express_ways:
        ref = _road_ref(way_tags, "expressway")
        if not ref:
            continue
        dist = float(geom.distance(way_geom))
        if named_d is None or dist < named_d:
            named_d = dist
            named = ref
    if named and named_d is not None and named_d <= 900:
        return named
    return ""


def _item(kind: str, name: str, distance: float, point: Point, label: str) -> dict:
    drive = None
    walk = None
    if kind in DRIVE_KINDS and distance >= 400:
        drive = max(1, int(round((distance / 1000) * 1.35 / 45 * 60)))
    if kind in WALK_KINDS:
        walk = max(1, int(round(distance / 1000 / 5 * 60)))
    adjacent = distance <= TOUCH_M
    return {
        "kind": kind,
        "label": label,
        "name": name,
        "distance_m": round(distance),
        "distance_label": format_distance_m(distance, adjacent=adjacent),
        "adjacent": adjacent,
        "drive_min": drive,
        "walk_min": walk,
        "x": round(point.x, 1),
        "y": round(point.y, 1),
    }


def _geom_2180(element: dict) -> BaseGeometry | None:
    if element.get("type") == "node" and element.get("lat") is not None and element.get("lon") is not None:
        x, y = TO_2180.transform(float(element["lon"]), float(element["lat"]))
        return Point(x, y)
    geometry = element.get("geometry")
    if geometry:
        return _coords_geom(geometry, closed_hint=_looks_area(element.get("tags") or {}))
    members = element.get("members") or []
    parts = []
    for member in members:
        if member.get("geometry"):
            part = _coords_geom(member["geometry"], closed_hint=_looks_area(element.get("tags") or {}))
            if part is not None:
                parts.append(part)
        elif member.get("lat") is not None and member.get("lon") is not None:
            x, y = TO_2180.transform(float(member["lon"]), float(member["lat"]))
            parts.append(Point(x, y))
    if parts:
        try:
            return unary_union(parts)
        except Exception:
            return parts[0]
    center = element.get("center") or {}
    if center.get("lat") is not None and center.get("lon") is not None:
        x, y = TO_2180.transform(float(center["lon"]), float(center["lat"]))
        return Point(x, y)
    return None


def _coords_geom(geometry: list, *, closed_hint: bool) -> BaseGeometry | None:
    coords = []
    for point in geometry:
        if point.get("lat") is None or point.get("lon") is None:
            continue
        coords.append(TO_2180.transform(float(point["lon"]), float(point["lat"])))
    if len(coords) >= 4 and (closed_hint or coords[0] == coords[-1]):
        ring = coords if coords[0] == coords[-1] else coords + [coords[0]]
        try:
            poly = Polygon(ring)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if not poly.is_empty:
                return poly
        except Exception:
            pass
    if len(coords) >= 2:
        return LineString(coords)
    if len(coords) == 1:
        return Point(coords[0])
    return None


def _looks_area(tags: dict) -> bool:
    return bool(
        tags.get("building")
        or tags.get("landuse")
        or tags.get("natural") in {"wood", "water", "scrub"}
        or tags.get("leisure")
        or tags.get("amenity")
        or tags.get("shop")
    )


def _marker_point(parcel: BaseGeometry, geom: BaseGeometry) -> Point:
    try:
        _origin, nearest = nearest_points(parcel, geom)
        return Point(nearest.x, nearest.y)
    except Exception:
        if isinstance(geom, Point):
            return geom
        centroid = geom.centroid
        return Point(centroid.x, centroid.y)


def _places(elements: list[dict]) -> list[dict]:
    places = []
    for element in elements:
        tags = element.get("tags") or {}
        place = tags.get("place")
        name = tags.get("name")
        if not place or not name:
            continue
        geom = _geom_2180(element)
        if geom is None:
            continue
        places.append({"place": place, "name": name, "geom": geom})
    return places


def _nearest_place_name(places: list[dict], origin: BaseGeometry, kinds: set[str]) -> str | None:
    best = None
    best_d = None
    for place in places:
        if place["place"] not in kinds:
            continue
        dist = float(origin.distance(place["geom"]))
        if best_d is None or dist < best_d:
            best_d = dist
            best = place["name"]
    return best


def _near_narrow_gauge(geom: BaseGeometry, narrow_rails: list[BaseGeometry]) -> bool:
    return any(float(geom.distance(rail)) <= 250 for rail in narrow_rails)


def _standard_station(tags: dict, geom: BaseGeometry, standard_rails: list, narrow_rails: list) -> bool:
    if _narrow_station(tags) or _near_narrow_gauge(geom, narrow_rails):
        return False
    if standard_rails:
        return any(float(geom.distance(rail)) <= 250 for rail in standard_rails)
    operator = f"{tags.get('operator') or ''} {tags.get('network') or ''}".upper()
    return tags.get("train") == "yes" or "PKP" in operator


def _narrow_station(tags: dict) -> bool:
    blob = " ".join(str(tags.get(key) or "") for key in ("name", "network", "operator", "station", "usage")).lower()
    return (
        "wąskotor" in blob
        or "waskotor" in blob
        or tags.get("station") == "narrow_gauge"
        or tags.get("usage") == "tourism"
        or str(tags.get("gauge") or "") in {"750", "785", "1000"}
    )


def _spread_marker(px: float, py: float, placed: list[tuple[float, float]], width: int, height: int) -> tuple[float, float]:
    def free(x, y):
        if not (14 <= x <= width - 14 and 14 <= y <= height - 14):
            return False
        return all((x - ox) ** 2 + (y - oy) ** 2 >= 26 ** 2 for ox, oy in placed)

    if free(px, py):
        return px, py
    for radius in (18, 28, 38, 48):
        for step in range(8):
            angle = step * math.pi / 4
            x = px + radius * math.cos(angle)
            y = py + radius * math.sin(angle)
            if free(x, y):
                return x, y
    return px, py


def _character(busy_distance: float | None, shops: int, schools: int, bus_distance: float | None) -> str:
    quiet = busy_distance is None or busy_distance >= 800
    lead = "Okolica spokojna" if quiet else "Okolica przy ruchliwej drodze"
    if busy_distance is None:
        road = "ruchliwej drogi w pobranym zasięgu nie znaleziono"
    else:
        road = f"najbliższa ruchliwa droga ok. {format_distance_m(busy_distance)}"
    bits = []
    if shops:
        bits.append(_plural(shops, "sklep", "sklepy", "sklepów"))
    if schools:
        bits.append(_plural(schools, "szkoła", "szkoły", "szkół"))
    if bus_distance is not None:
        bits.append(f"przystanek {format_distance_m(bus_distance)}")
    inside = ", ".join(bits) if bits else "brak sklepu i szkoły"
    return f"{lead}: {road}, w promieniu 2 km: {inside}."


def _plural(count: int, one: str, few: str, many: str) -> str:
    if count == 1:
        word = one
    elif 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        word = few
    else:
        word = many
    return f"{count} {word}"


def _paste_osm_tiles(image, minx, miny, maxx, maxy, width, height) -> bool:
    try:
        from io import BytesIO

        from PIL import Image

        west, south = TO_4326.transform(minx, miny)
        east, north = TO_4326.transform(maxx, maxy)
        zoom = 13
        for candidate in range(15, 11, -1):
            tiles = _tile_range(west, south, east, north, candidate)
            if tiles[2] - tiles[0] <= 4 and tiles[3] - tiles[1] <= 4:
                zoom = candidate
                break
        x0, y0, x1, y1 = _tile_range(west, south, east, north, zoom)
        headers = {"User-Agent": OVERPASS_UA or USER_AGENT}
        mosaic = Image.new("RGB", ((x1 - x0 + 1) * 256, (y1 - y0 + 1) * 256), (236, 240, 234))
        transport = httpx.HTTPTransport(local_address="0.0.0.0", retries=0)
        fetched = 0
        with httpx.Client(timeout=8.0, follow_redirects=True, transport=transport, headers=headers) as client:
            for tx in range(x0, x1 + 1):
                for ty in range(y0, y1 + 1):
                    url = f"https://tile.openstreetmap.org/{zoom}/{tx}/{ty}.png"
                    try:
                        response = client.get(url)
                    except Exception:
                        continue
                    if response.status_code != 200:
                        continue
                    tile = Image.open(BytesIO(response.content)).convert("RGB")
                    mosaic.paste(tile, ((tx - x0) * 256, (ty - y0) * 256))
                    fetched += 1
        if not fetched:
            return False
        # Przytnij mozaikę do widoku mapy.
        def tile_xy(lon, lat):
            n = 2 ** zoom
            x = (lon + 180) / 360 * n
            lat_r = math.radians(lat)
            y = (1 - math.log(math.tan(lat_r) + 1 / math.cos(lat_r)) / math.pi) / 2 * n
            return x, y

        left, top = tile_xy(west, north)
        right, bottom = tile_xy(east, south)
        crop = mosaic.crop(
            (
                int((left - x0) * 256),
                int((top - y0) * 256),
                int((right - x0) * 256),
                int((bottom - y0) * 256),
            )
        )
        if crop.size[0] < 8 or crop.size[1] < 8:
            return False
        fitted = crop.resize((width, height))
        image.paste(fitted, (0, 0))
        return True
    except Exception as exc:
        log.info("Podkład OSM mapki okolicy pominięty: %s", exc)
        return False


def _tile_range(west, south, east, north, zoom) -> tuple[int, int, int, int]:
    def tile_xy(lon, lat):
        n = 2 ** zoom
        x = int((lon + 180) / 360 * n)
        lat_r = math.radians(max(min(lat, 85), -85))
        y = int((1 - math.log(math.tan(lat_r) + 1 / math.cos(lat_r)) / math.pi) / 2 * n)
        return x, y

    x0, y1 = tile_xy(west, south)
    x1, y0 = tile_xy(east, north)
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def _draw_north(draw, width: int) -> None:
    x, y = width - 36, 28
    draw.ellipse((x - 16, y - 20, x + 16, y + 28), fill=(255, 255, 255))
    draw.polygon([(x, y - 14), (x - 8, y + 10), (x + 8, y + 10)], fill=(30, 30, 30))
    draw.polygon([(x, y - 14), (x - 8, y + 10), (x, y + 3)], fill=(180, 32, 32))
    draw.text((x - 5, y + 12), "N", fill=(20, 20, 20))


def _draw_scale(draw, span_m: float, width: int, height: int, font) -> None:
    metres_per_px = span_m / max(width - 24, 1)
    target = 200
    for candidate in (100, 200, 250, 500, 1000):
        if candidate / metres_per_px <= width * 0.28:
            target = candidate
    bar = max(36, int(round(target / metres_per_px)))
    x0, y0 = 18, height - 22
    draw.rectangle((x0 - 6, y0 - 18, x0 + bar + 8, y0 + 10), fill=(255, 255, 255))
    draw.line((x0, y0, x0 + bar, y0), fill=(20, 20, 20), width=3)
    label = f"{target} m" if target < 1000 else "1 km"
    draw.text((x0, y0 - 16), label, font=font, fill=(20, 20, 20))
