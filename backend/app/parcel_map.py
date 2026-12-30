"""Statyczny rysunek działki na podkładzie WMS do raportu PDF."""

from __future__ import annotations

import io
import logging
import os

import httpx
from PIL import Image, ImageDraw
from pyproj import Transformer
from shapely.geometry import MultiPolygon, Polygon, shape
from shapely.ops import transform as shp_transform

from app.config import HTTP_TIMEOUT, KIEG_WMS, USER_AGENT

log = logging.getLogger(__name__)

ORTO_WMS = "https://mapy.geoportal.gov.pl/wss/service/PZGIK/ORTO/WMS/StandardResolution"
TO_2180 = Transformer.from_crs(4326, 2180, always_xy=True)
MAP_WIDTH = 980
MAP_HEIGHT = 620
PAD_RATIO = 0.28

ZONE_FILL = {
    "building": (46, 125, 90, 90),
    "non_building": (196, 154, 58, 80),
    "road": (90, 90, 90, 90),
    "ouz": (40, 110, 170, 70),
}


def render_parcel_map(report: dict) -> bytes | None:
    """Zwraca PNG z obrysem działki. None, gdy nie ma geometrii albo rysunek się nie udał."""
    try:
        geom_4326 = _parcel_geometry(report)
        if geom_4326 is None:
            return None
        geom_2180 = shp_transform(TO_2180.transform, geom_4326)
        if geom_2180.is_empty:
            return None
        bounds = _padded_bounds(geom_2180.bounds)
        skip_wms = os.environ.get("PARCEL_PDF_SKIP_WMS", "").strip() in {"1", "true", "yes"}
        basemap = None if skip_wms else _fetch_basemap(bounds)
        canvas = basemap if basemap is not None else Image.new("RGB", (MAP_WIDTH, MAP_HEIGHT), (236, 239, 232))
        canvas = canvas.convert("RGBA")
        overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay, "RGBA")
        _draw_zones(draw, report, bounds, canvas.size)
        _draw_polygon(draw, geom_2180, bounds, canvas.size, outline=(180, 32, 32, 255), width=4)
        composed = Image.alpha_composite(canvas, overlay).convert("RGB")
        buf = io.BytesIO()
        composed.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception as exc:
        log.info("Mapa działki do PDF pominięta: %s", exc)
        return None


def _parcel_geometry(report: dict):
    geojson = report.get("geojson") or {}
    geometry = geojson.get("geometry") if geojson.get("type") == "Feature" else geojson
    if not geometry and report.get("wkt"):
        from shapely import wkt as shapely_wkt

        geom_2180 = shapely_wkt.loads(report["wkt"])
        to_4326 = Transformer.from_crs(2180, 4326, always_xy=True)
        return shp_transform(to_4326.transform, geom_2180)
    if not geometry:
        return None
    geom = shape(geometry)
    if geom.is_empty:
        return None
    return geom


def _padded_bounds(bounds: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    minx, miny, maxx, maxy = bounds
    width = max(maxx - minx, 40.0)
    height = max(maxy - miny, 40.0)
    pad_x = width * PAD_RATIO
    pad_y = height * PAD_RATIO
    # Dopasowanie do proporcji rysunku, żeby działka nie była rozciągnięta.
    target = MAP_WIDTH / MAP_HEIGHT
    cx = (minx + maxx) / 2
    cy = (miny + maxy) / 2
    half_w = width / 2 + pad_x
    half_h = height / 2 + pad_y
    if half_w / half_h < target:
        half_w = half_h * target
    else:
        half_h = half_w / target
    return (cx - half_w, cy - half_h, cx + half_w, cy + half_h)


def _fetch_basemap(bounds: tuple[float, float, float, float]) -> Image.Image | None:
    timeout = min(max(HTTP_TIMEOUT, 6), 12)
    headers = {"User-Agent": USER_AGENT, "Accept": "image/png,image/jpeg,image/*"}
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as http:
            ortho = _get_map(http, ORTO_WMS, "Raster", bounds, "image/jpeg")
            parcels = _get_map(http, KIEG_WMS, "dzialki,numery_dzialek", bounds, "image/png")
    except Exception as exc:
        log.info("Podkład WMS do PDF niedostępny: %s", exc)
        return None
    if ortho is None and parcels is None:
        return None
    if ortho is None:
        base = Image.new("RGBA", (MAP_WIDTH, MAP_HEIGHT), (236, 239, 232, 255))
    else:
        base = ortho.convert("RGBA").resize((MAP_WIDTH, MAP_HEIGHT), Image.Resampling.BILINEAR)
    if parcels is not None:
        layer = parcels.convert("RGBA").resize((MAP_WIDTH, MAP_HEIGHT), Image.Resampling.BILINEAR)
        base = Image.alpha_composite(base, layer)
    return base.convert("RGB")


def _get_map(
    http: httpx.Client,
    url: str,
    layers: str,
    bounds: tuple[float, float, float, float],
    image_format: str,
) -> Image.Image | None:
    minx, miny, maxx, maxy = bounds
    params = {
        "SERVICE": "WMS",
        "VERSION": "1.1.1",
        "REQUEST": "GetMap",
        "LAYERS": layers,
        "STYLES": "",
        "SRS": "EPSG:2180",
        "BBOX": f"{minx:.3f},{miny:.3f},{maxx:.3f},{maxy:.3f}",
        "WIDTH": str(MAP_WIDTH),
        "HEIGHT": str(MAP_HEIGHT),
        "FORMAT": image_format,
        "TRANSPARENT": "TRUE",
    }
    try:
        response = http.get(url, params=params)
        response.raise_for_status()
        content_type = (response.headers.get("content-type") or "").lower()
        if "image" not in content_type and not response.content.startswith((b"\x89PNG", b"\xff\xd8")):
            return None
        image = Image.open(io.BytesIO(response.content))
        image.load()
        return image
    except Exception as exc:
        log.info("WMS GetMap %s pominięty: %s", layers, exc)
        return None


def _draw_zones(draw: ImageDraw.ImageDraw, report: dict, bounds, size) -> None:
    collection = report.get("zone_geojson") or (report.get("zoning") or {}).get("zone_geojson") or {}
    for feature in collection.get("features") or []:
        kind = ((feature.get("properties") or {}).get("class")) or ""
        fill = ZONE_FILL.get(kind)
        if not fill:
            continue
        geometry = feature.get("geometry")
        if not geometry:
            continue
        try:
            geom_4326 = shape(geometry)
            geom_2180 = shp_transform(TO_2180.transform, geom_4326)
        except Exception:
            continue
        _draw_polygon(draw, geom_2180, bounds, size, fill=fill, outline=None, width=1)


def _draw_polygon(draw, geom, bounds, size, *, fill=None, outline=None, width: int = 3) -> None:
    polygons: list[Polygon] = []
    if isinstance(geom, Polygon):
        polygons = [geom]
    elif isinstance(geom, MultiPolygon):
        polygons = list(geom.geoms)
    elif getattr(geom, "geom_type", "") == "GeometryCollection":
        for part in geom.geoms:
            if isinstance(part, Polygon):
                polygons.append(part)
            elif isinstance(part, MultiPolygon):
                polygons.extend(list(part.geoms))
    for polygon in polygons:
        if polygon.is_empty:
            continue
        exterior = [_project(x, y, bounds, size) for x, y in polygon.exterior.coords]
        if len(exterior) >= 3:
            draw.polygon(exterior, fill=fill, outline=outline)
            if outline and width > 1:
                draw.line(exterior + [exterior[0]], fill=outline, width=width)
        for ring in polygon.interiors:
            hole = [_project(x, y, bounds, size) for x, y in ring.coords]
            if len(hole) >= 3:
                draw.polygon(hole, fill=(0, 0, 0, 0), outline=outline)


def _project(x: float, y: float, bounds, size) -> tuple[int, int]:
    minx, miny, maxx, maxy = bounds
    width, height = size
    px = (x - minx) / max(maxx - minx, 1e-9) * (width - 1)
    py = (maxy - y) / max(maxy - miny, 1e-9) * (height - 1)
    return int(round(px)), int(round(py))
