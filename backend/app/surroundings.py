"""Położenie i okolica z OpenStreetMap. Brak odpowiedzi nie psuje analizy."""

from __future__ import annotations

import logging
import math
import time

import httpx
from pyproj import Transformer
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform

from app.config import OVERPASS_ENDPOINTS, USER_AGENT

log = logging.getLogger(__name__)

TO_2180 = Transformer.from_crs(4326, 2180, always_xy=True)
CACHE_TTL_S = 6 * 3600
_CACHE: dict[str, tuple[float, dict]] = {}

AMENITY_KINDS = {
    "shop": "sklep",
    "school": "szkoła",
    "kindergarten": "przedszkole",
    "clinic": "przychodnia",
    "pharmacy": "apteka",
}


def analyze_surroundings(http: httpx.Client, parcel: BaseGeometry, lat: float, lon: float) -> dict:
    empty = {
        "available": False,
        "note": "Danych o okolicy z OpenStreetMap nie pobrano.",
        "distance_note": "Odległości są w linii prostej od obrysu działki.",
        "items": [],
        "heritage": [],
        "character": None,
    }
    if parcel is None or parcel.is_empty:
        return empty
    key = f"{lat:.4f},{lon:.4f}"
    cached = _CACHE.get(key)
    if cached and time.time() - cached[0] < CACHE_TTL_S:
        payload = cached[1]
    else:
        payload = _fetch(http, lat, lon)
        if payload is None:
            return empty
        _CACHE[key] = (time.time(), payload)
    try:
        return summarize_surroundings(payload, parcel)
    except Exception as exc:
        log.info("Okolica OSM pominięta: %s", exc)
        return empty


def summarize_surroundings(payload: dict, parcel: BaseGeometry) -> dict:
    elements = payload.get("elements") or []
    found: dict[str, dict] = {}
    heritage = []
    services_2km = 0
    busy_distance = None
    for element in elements:
        tags = element.get("tags") or {}
        point = _point_2180(element)
        if point is None:
            continue
        distance = float(parcel.distance(point))
        name = tags.get("name") or tags.get("ref") or ""
        kind = _kind(tags)
        if kind is None:
            continue
        if kind in {"shop", "school", "kindergarten", "clinic", "pharmacy"} and distance <= 2000:
            services_2km += 1
        if kind == "busy_road":
            busy_distance = distance if busy_distance is None else min(busy_distance, distance)
        if kind == "heritage":
            if distance <= 3000 and name:
                heritage.append(_item(kind, name, distance, point))
            continue
        current = found.get(kind)
        if current is None or distance < current["distance_m"]:
            found[kind] = _item(kind, name or _fallback_name(kind, tags), distance, point)
    busy_candidates = [
        found[key]["distance_m"]
        for key in ("expressway", "national_road")
        if key in found
    ]
    if busy_candidates:
        busy_distance = min(busy_candidates)
    heritage.sort(key=lambda item: item["distance_m"])
    items = [found[key] for key in (
        "expressway", "national_road", "regional_road", "bus_stop", "rail",
        "shop", "school", "kindergarten", "clinic", "pharmacy",
        "settlement", "town", "forest", "water", "park",
    ) if key in found]
    character = _character(busy_distance, services_2km)
    return {
        "available": True,
        "note": "Odległości podano w linii prostej od obrysu działki, nie wzdłuż drogi.",
        "distance_note": "Odległości są w linii prostej od obrysu działki.",
        "items": items,
        "heritage": heritage[:5],
        "character": character,
        "services_within_2km": services_2km,
        "source": "OpenStreetMap contributors, ODbL",
    }


def render_surroundings_map(report: dict) -> bytes | None:
    """Mały rysunek działki i najbliższych obiektów. Bez podkładu sieciowego."""
    surroundings = report.get("surroundings") or {}
    if not surroundings.get("available"):
        return None
    try:
        from io import BytesIO

        from PIL import Image, ImageDraw

        from app.parcel_map import TO_2180 as MAP_TO_2180
        from app.parcel_map import _parcel_geometry

        geom_4326 = _parcel_geometry(report)
        if geom_4326 is None:
            return None
        parcel = transform(MAP_TO_2180.transform, geom_4326)
        points = []
        for item in (surroundings.get("items") or []) + (surroundings.get("heritage") or []):
            if item.get("x") is None or item.get("y") is None:
                continue
            points.append(item)
        if not points:
            return None
        xs = [parcel.bounds[0], parcel.bounds[2]] + [item["x"] for item in points]
        ys = [parcel.bounds[1], parcel.bounds[3]] + [item["y"] for item in points]
        pad = 180
        minx, maxx = min(xs) - pad, max(xs) + pad
        miny, maxy = min(ys) - pad, max(ys) + pad
        width, height = 720, 420
        image = Image.new("RGB", (width, height), (244, 246, 242))
        draw = ImageDraw.Draw(image)

        def project(x, y):
            px = (x - minx) / max(maxx - minx, 1) * (width - 20) + 10
            py = (maxy - y) / max(maxy - miny, 1) * (height - 20) + 10
            return px, py

        rings = []
        geoms = parcel.geoms if parcel.geom_type == "MultiPolygon" else [parcel]
        for geom in geoms:
            rings.append([project(x, y) for x, y in geom.exterior.coords])
        for ring in rings:
            draw.polygon(ring, outline=(180, 0, 140), fill=(230, 210, 225))
        for item in points[:12]:
            px, py = project(item["x"], item["y"])
            draw.ellipse((px - 4, py - 4, px + 4, py + 4), fill=(20, 70, 110))
            label = (item.get("name") or item.get("label") or "")[:22]
            if label:
                draw.text((px + 6, py - 6), label, fill=(20, 30, 40))
        buf = BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()
    except Exception as exc:
        log.info("Mapka okolicy pominięta: %s", exc)
        return None


def _fetch(http: httpx.Client, lat: float, lon: float) -> dict | None:
    query = f"""
[out:json][timeout:25];
(
  way["highway"~"^(motorway|motorway_link|trunk|trunk_link)$"](around:20000,{lat},{lon});
  node["highway"="motorway_junction"](around:20000,{lat},{lon});
  way["highway"="primary"](around:12000,{lat},{lon});
  way["highway"="secondary"](around:10000,{lat},{lon});
  node["highway"="bus_stop"](around:5000,{lat},{lon});
  node["railway"~"^(station|halt)$"](around:15000,{lat},{lon});
  node["public_transport"="station"](around:15000,{lat},{lon});
  nwr["shop"~"^(supermarket|convenience|mall)$"](around:6000,{lat},{lon});
  nwr["amenity"="school"](around:6000,{lat},{lon});
  nwr["amenity"="kindergarten"](around:6000,{lat},{lon});
  nwr["amenity"~"^(clinic|doctors)$"](around:6000,{lat},{lon});
  nwr["amenity"="pharmacy"](around:6000,{lat},{lon});
  node["place"~"^(city|town|village|hamlet|suburb)$"](around:25000,{lat},{lon});
  way["landuse"="residential"](around:5000,{lat},{lon});
  way["landuse"="forest"](around:4000,{lat},{lon});
  way["natural"="wood"](around:4000,{lat},{lon});
  way["natural"="water"](around:4000,{lat},{lon});
  way["leisure"~"^(park|nature_reserve)$"](around:4000,{lat},{lon});
  nwr["historic"](around:3000,{lat},{lon});
  nwr["heritage"](around:3000,{lat},{lon});
);
out center tags;
""".strip()
    headers = {"User-Agent": USER_AGENT}
    for endpoint in OVERPASS_ENDPOINTS:
        try:
            response = http.post(endpoint, data={"data": query}, timeout=30, headers=headers)
            if response.status_code != 200 or not response.text.lstrip().startswith("{"):
                continue
            payload = response.json()
            if isinstance(payload, dict) and "elements" in payload:
                return payload
        except Exception as exc:
            log.info("Overpass okolicy niedostępny: %s", exc)
    return None


def _kind(tags: dict) -> str | None:
    highway = tags.get("highway")
    ref = str(tags.get("ref") or "")
    if highway in {"motorway", "motorway_link", "trunk", "trunk_link"} or tags.get("highway") == "motorway_junction":
        return "expressway"
    if highway == "primary" or ref.upper().startswith("DK") or (ref.isdigit() and highway == "primary"):
        return "national_road"
    if highway == "secondary":
        return "regional_road"
    if highway == "bus_stop" or tags.get("public_transport") == "platform" and tags.get("bus") == "yes":
        return "bus_stop"
    if tags.get("railway") in {"station", "halt"} or tags.get("public_transport") == "station":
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
    if tags.get("place") in {"village", "hamlet", "suburb"} or tags.get("landuse") == "residential":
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
    if highway in {"primary", "trunk", "motorway"}:
        return "busy_road"
    return None


def _fallback_name(kind: str, tags: dict) -> str:
    if tags.get("ref"):
        return str(tags["ref"])
    labels = {
        "expressway": "droga ekspresowa lub główna",
        "national_road": "droga krajowa",
        "regional_road": "droga wojewódzka",
        "bus_stop": "przystanek autobusowy",
        "rail": "stacja kolejowa",
        "shop": "sklep",
        "school": "szkoła",
        "kindergarten": "przedszkole",
        "clinic": "przychodnia",
        "pharmacy": "apteka",
        "settlement": "zabudowa",
        "town": "miasto",
        "forest": "las",
        "water": "woda",
        "park": "teren zielony",
    }
    return labels.get(kind, "obiekt")


def _item(kind: str, name: str, distance: float, point: Point) -> dict:
    minutes = None
    if distance >= 400:
        minutes = max(1, int(round((distance / 1000) * 1.35 / 45 * 60)))
    return {
        "kind": kind,
        "name": name,
        "distance_m": round(distance),
        "adjacent": distance <= 15,
        "drive_min": minutes,
        "x": round(point.x, 1),
        "y": round(point.y, 1),
    }


def _point_2180(element: dict) -> Point | None:
    lat = element.get("lat")
    lon = element.get("lon")
    center = element.get("center") or {}
    if lat is None:
        lat = center.get("lat")
        lon = center.get("lon")
    if lat is None or lon is None:
        return None
    x, y = TO_2180.transform(float(lon), float(lat))
    return Point(x, y)


def _character(busy_distance: float | None, services_2km: int) -> str:
    quiet = busy_distance is None or busy_distance >= 800
    if quiet and services_2km <= 2:
        return "Okolica jest spokojna: ruchliwa droga jest dalej niż 800 m, a w promieniu 2 km jest niewiele usług."
    if services_2km >= 4:
        return "W promieniu 2 km jest kilka usług codziennych, więc okolica leży blisko udogodnień."
    if not quiet:
        return "Ruchliwa droga jest bliżej niż 800 m, a liczba usług w promieniu 2 km jest umiarkowana."
    return "Okolica łączy spokojniejsze położenie z częścią usług w promieniu 2 km."
