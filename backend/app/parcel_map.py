"""Statyczny rysunek działki na podkładzie WMS do raportu PDF."""

from __future__ import annotations

import io
import logging
import os
import time

import httpx
from PIL import Image, ImageDraw, ImageFont
from pyproj import Transformer
from shapely.geometry import MultiPolygon, Polygon, shape
from shapely.ops import transform as shp_transform

from app.config import HTTP_TIMEOUT, KIEG_WMS, USER_AGENT

log = logging.getLogger(__name__)

ORTO_WMS = "https://mapy.geoportal.gov.pl/wss/service/PZGIK/ORTO/WMS/StandardResolution"
TO_2180 = Transformer.from_crs(4326, 2180, always_xy=True)
MAP_WIDTH = 980
MAP_HEIGHT = 560
LEGEND_HEIGHT = 148
PAD_RATIO = 0.28
FONT_PATH = os.path.join(os.path.dirname(__file__), "fonts", "DejaVuSans.ttf")
FONT_BOLD_PATH = os.path.join(os.path.dirname(__file__), "fonts", "DejaVuSans-Bold.ttf")

ZONE_FILL = {
    "building": (46, 125, 90, 110),
    "non_building": (196, 154, 58, 110),
    "road": (90, 90, 90, 120),
    "ouz": (40, 110, 170, 90),
}
ZONE_LABELS = {
    "building": "strefa budowlana",
    "non_building": "strefa rolna / niebudowlana",
    "road": "droga",
    "ouz": "OUZ",
}


def render_parcel_map(report: dict) -> bytes | None:
    png, _basemap = render_parcel_map_with_meta(report)
    return png


def render_parcel_map_with_meta(report: dict) -> tuple[bytes | None, bool]:
    """Zwraca PNG z obrysem działki, legendą, skalą i strzałką północy."""
    try:
        geom_4326 = _parcel_geometry(report)
        if geom_4326 is None:
            return None, False
        geom_2180 = shp_transform(TO_2180.transform, geom_4326)
        if geom_2180.is_empty:
            return None, False
        bounds = _padded_bounds(geom_2180.bounds)
        skip_wms = os.environ.get("PARCEL_PDF_SKIP_WMS", "").strip() in {"1", "true", "yes"}
        basemap = None if skip_wms else _fetch_basemap(bounds)
        canvas = basemap if basemap is not None else Image.new("RGB", (MAP_WIDTH, MAP_HEIGHT), (236, 239, 232))
        canvas = canvas.convert("RGBA")
        overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay, "RGBA")
        _draw_zones(draw, report, bounds, canvas.size)
        if not skip_wms:
            _draw_networks(overlay, bounds, canvas.size)
        _draw_polygon(draw, geom_2180, bounds, canvas.size, outline=(255, 255, 255, 255), width=8)
        _draw_polygon(draw, geom_2180, bounds, canvas.size, outline=(180, 0, 140, 255), width=4)
        _draw_parcel_label(draw, geom_2180, bounds, canvas.size, report)
        composed = Image.alpha_composite(canvas, overlay).convert("RGB")
        _draw_north(composed)
        _draw_scale(composed, bounds)
        framed = _with_legend(composed, report)
        buf = io.BytesIO()
        framed.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), basemap is not None
    except Exception as exc:
        log.info("Mapa działki do PDF pominięta: %s", exc)
        return None, False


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


def _draw_networks(overlay: Image.Image, bounds, size) -> None:
    try:
        from app.gesut import fetch_network_overlay

        timeout = min(max(HTTP_TIMEOUT, 6), 12)
        headers = {"User-Agent": USER_AGENT, "Accept": "image/png"}
        with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as http:
            layer = fetch_network_overlay(http, bounds, size)
        if layer is not None:
            overlay.alpha_composite(layer)
    except Exception as exc:
        log.info("Sieci GESUT na mapie pominięte: %s", exc)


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
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            response = http.get(url, params=params)
            response.raise_for_status()
            content_type = (response.headers.get("content-type") or "").lower()
            if "image" not in content_type and not response.content.startswith((b"\x89PNG", b"\xff\xd8")):
                raise RuntimeError("WMS nie zwrócił obrazu")
            image = Image.open(io.BytesIO(response.content))
            image.load()
            return image
        except Exception as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.4 * (2 ** attempt))
    log.info("WMS GetMap %s pominięty: %s", layers, last_exc)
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


def _draw_parcel_label(draw, geom, bounds, size, report: dict) -> None:
    label = str(report.get("parcel_number") or "").strip()
    if not label:
        return
    cx, cy = geom.centroid.x, geom.centroid.y
    px, py = _project(cx, cy, bounds, size)
    font = _font(22, bold=True)
    text = f"dz. {label}"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x0, y0 = px - tw / 2 - 6, py - th / 2 - 4
    draw.rounded_rectangle((x0, y0, x0 + tw + 12, y0 + th + 8), radius=4, fill=(255, 255, 255, 220))
    draw.text((px - tw / 2, py - th / 2 - 1), text, font=font, fill=(120, 20, 20, 255))


def _draw_north(image: Image.Image) -> None:
    draw = ImageDraw.Draw(image)
    x, y = image.size[0] - 42, 28
    draw.ellipse((x - 18, y - 24, x + 18, y + 34), fill=(255, 255, 255))
    draw.polygon([(x, y - 16), (x - 9, y + 12), (x + 9, y + 12)], fill=(30, 30, 30))
    draw.polygon([(x, y - 16), (x - 9, y + 12), (x, y + 4)], fill=(180, 32, 32))
    font = _font(16, bold=True)
    draw.text((x - 6, y + 14), "N", font=font, fill=(20, 20, 20))


def _draw_scale(image: Image.Image, bounds) -> None:
    minx, _miny, maxx, _maxy = bounds
    metres_per_px = (maxx - minx) / max(image.size[0] - 1, 1)
    target_m = 50
    for candidate in (20, 25, 50, 100, 150, 200, 250, 500):
        if candidate / metres_per_px <= image.size[0] * 0.28:
            target_m = candidate
    bar_px = max(40, int(round(target_m / metres_per_px)))
    draw = ImageDraw.Draw(image)
    x0, y0 = 24, image.size[1] - 28
    draw.rectangle((x0 - 8, y0 - 22, x0 + bar_px + 8, y0 + 12), fill=(255, 255, 255))
    draw.line((x0, y0, x0 + bar_px, y0), fill=(20, 20, 20), width=4)
    draw.line((x0, y0 - 6, x0, y0 + 6), fill=(20, 20, 20), width=3)
    draw.line((x0 + bar_px, y0 - 6, x0 + bar_px, y0 + 6), fill=(20, 20, 20), width=3)
    label = f"{target_m} m".replace(" ", "\u00a0")
    if target_m >= 1000:
        label = f"{target_m // 1000}\u00a0km"
    font = _font(15, bold=True)
    draw.text((x0, y0 - 20), label, font=font, fill=(20, 20, 20))


def _with_legend(image: Image.Image, report: dict) -> Image.Image:
    framed = Image.new("RGB", (image.size[0], image.size[1] + LEGEND_HEIGHT), (255, 255, 255))
    framed.paste(image, (0, 0))
    draw = ImageDraw.Draw(framed)
    font = _font(15)
    bold = _font(15, bold=True)
    y = image.size[1] + 10
    draw.text((16, y), "Legenda", font=bold, fill=(20, 40, 40))
    items = [
        ((180, 0, 140), "obrys działki"),
        (ZONE_FILL["building"][:3], ZONE_LABELS["building"]),
        (ZONE_FILL["non_building"][:3], ZONE_LABELS["non_building"]),
        (ZONE_FILL["road"][:3], ZONE_LABELS["road"]),
        (ZONE_FILL["ouz"][:3], ZONE_LABELS["ouz"]),
    ]
    network_items = [
        ((220, 0, 0), "prąd"),
        ((0, 0, 220), "woda"),
        ((191, 191, 0), "gaz"),
        ((128, 51, 0), "kanalizacja"),
    ]
    def _legend_row(entries, y):
        x = 16
        for color, label in entries:
            draw.rectangle((x, y, x + 22, y + 16), fill=color, outline=(40, 40, 40))
            draw.text((x + 28, y - 1), label, font=font, fill=(20, 20, 20))
            x += 28 + int(draw.textlength(label, font=font)) + 22
        return y

    _legend_row(items, image.size[1] + 36)
    _legend_row(network_items, image.size[1] + 62)
    caption = "Skala i strzałka północy dotyczą rysunku działki w układzie EPSG:2180."
    draw.text((16, image.size[1] + LEGEND_HEIGHT - 24), caption, font=_font(13), fill=(70, 80, 80))
    return framed


def _font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = FONT_BOLD_PATH if bold else FONT_PATH
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def _project(x: float, y: float, bounds, size) -> tuple[int, int]:
    minx, miny, maxx, maxy = bounds
    width, height = size
    px = (x - minx) / max(maxx - minx, 1e-9) * (width - 1)
    py = (maxy - y) / max(maxy - miny, 1e-9) * (height - 1)
    return int(round(px)), int(round(py))
