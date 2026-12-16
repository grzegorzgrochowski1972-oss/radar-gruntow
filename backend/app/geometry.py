"""Miary kształtu działki w układzie metrycznym (EPSG:2180)."""

from __future__ import annotations

import math

from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry

# Drogi uznawane w OSM za publiczne (przybliżenie, nie rejestr dróg publicznych).
PUBLIC_HIGHWAYS = {
    "motorway",
    "trunk",
    "primary",
    "secondary",
    "tertiary",
    "unclassified",
    "residential",
    "living_street",
}
PRIVATE_ACCESS = {"private", "no", "customers", "permit"}


def as_multipolygon(geom: BaseGeometry) -> MultiPolygon:
    if geom.is_empty:
        raise ValueError("Pusta geometria działki")
    if isinstance(geom, MultiPolygon):
        return geom
    if isinstance(geom, Polygon):
        return MultiPolygon([geom])
    if geom.geom_type == "GeometryCollection":
        polys = [g for g in geom.geoms if isinstance(g, (Polygon, MultiPolygon))]
        if not polys:
            raise ValueError("Geometria działki nie jest poligonem")
        return as_multipolygon(polys[0] if len(polys) == 1 else MultiPolygon(
            [p for g in polys for p in (g.geoms if isinstance(g, MultiPolygon) else [g])]
        ))
    raise ValueError(f"Nieobsługiwany typ geometrii: {geom.geom_type}")


def shape_metrics(geom: BaseGeometry) -> dict:
    """Powierzchnia z geometrii, zwartość i szerokość minimalnego prostokąta."""
    area = float(geom.area)
    perimeter = float(geom.length)
    compactness = None
    if area > 0 and perimeter > 0:
        compactness = round((4 * math.pi * area) / (perimeter ** 2), 3)
    width, length = _rectangle_sides(geom)
    return {
        "area_m2": round(area, 1),
        "perimeter_m": round(perimeter, 1),
        "compactness": compactness,
        "min_width_m": None if width is None else round(width, 1),
        "max_length_m": None if length is None else round(length, 1),
        "compactness_label": compactness_label(compactness),
        "width_label": width_label(width),
    }


def compactness_label(value: float | None) -> str | None:
    if value is None:
        return None
    if value >= 0.7:
        return "kształt zbity"
    if value >= 0.45:
        return "kształt umiarkowanie zwarty"
    if value >= 0.25:
        return "kształt wydłużony"
    return "bardzo wąski pas"


def width_label(width_m: float | None) -> str | None:
    if width_m is None:
        return None
    if width_m >= 40:
        return "szerokość pozwala myśleć o jednym rzędzie działek wzdłuż drogi wewnętrznej"
    if width_m >= 22:
        return "działka wąska — podział na rząd działek budowlanych jest trudny"
    return "działka bardzo wąska"


def _rectangle_sides(geom: BaseGeometry) -> tuple[float | None, float | None]:
    try:
        rect = geom.minimum_rotated_rectangle
    except Exception:
        return None, None
    if rect is None or rect.is_empty or not hasattr(rect, "exterior"):
        return None, None
    coords = list(rect.exterior.coords)
    if len(coords) < 4:
        return None, None
    edges = []
    for i in range(len(coords) - 1):
        dx = coords[i + 1][0] - coords[i][0]
        dy = coords[i + 1][1] - coords[i][1]
        edges.append(math.hypot(dx, dy))
    edges = [e for e in edges if e > 0.01]
    if len(edges) < 2:
        return None, None
    return min(edges), max(edges)


def assess_vectors(
    parcel: BaseGeometry,
    roads: list[dict],
    buildings: list[BaseGeometry],
    power_lines: list[BaseGeometry],
    *,
    road_touch_m: float = 15.0,
    neighbor_radius_m: float = 100.0,
) -> dict:
    """Odległości do dróg, budynków i linii energetycznych. Geometrie w metrach."""
    public = []
    other = []
    for road in roads:
        highway = (road.get("highway") or "").lower()
        access = (road.get("access") or "").lower()
        geom = road["geom"]
        if geom is None or geom.is_empty:
            continue
        dist = float(parcel.distance(geom))
        item = {
            "distance_m": round(dist),
            "highway": highway,
            "name": road.get("name") or None,
            "access": access or None,
        }
        if highway in PUBLIC_HIGHWAYS and access not in PRIVATE_ACCESS:
            public.append(item)
        else:
            other.append(item)

    public.sort(key=lambda item: item["distance_m"])
    other.sort(key=lambda item: item["distance_m"])
    nearest_public = public[0] if public else None
    nearest_other = other[0] if other else None

    building_count = 0
    for building in buildings:
        if building is None or building.is_empty:
            continue
        if float(parcel.distance(building)) <= neighbor_radius_m:
            building_count += 1

    power_dist = None
    for line in power_lines:
        if line is None or line.is_empty:
            continue
        dist = float(parcel.distance(line))
        if power_dist is None or dist < power_dist:
            power_dist = dist

    direct = None
    if nearest_public is not None:
        direct = nearest_public["distance_m"] <= road_touch_m

    return {
        "direct_public_road_access": direct,
        "dist_to_public_road_m": None if nearest_public is None else nearest_public["distance_m"],
        "nearest_public_road": nearest_public,
        "nearest_other_way": nearest_other,
        "public_road_count": len(public),
        "neighbors_with_buildings_100m": building_count,
        "dist_to_power_m": None if power_dist is None else round(power_dist),
    }
