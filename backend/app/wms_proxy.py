"""Kafelki WMS dla MapLibre. POG i część usług gminnych idą w EPSG:2180."""

from __future__ import annotations

import io
import logging
import math
import threading
from collections import OrderedDict

import httpx
from PIL import Image
from pyproj import Transformer

from app.config import (
    HTTP_TIMEOUT,
    KIEG_WMS,
    KIMPZP_WMS,
    KINA_WMS,
    PLAN_OGOLNY_WMS,
    USER_AGENT,
)
from app.eziudp import discover_gmina_services

log = logging.getLogger(__name__)

TILE_SIZE = 256
ORIGIN = 20037508.342789244
WHITE_MIN = 250
CACHE_LIMIT = 512

TO_2180 = Transformer.from_crs(3857, 2180, always_xy=True)
TO_3857 = Transformer.from_crs(2180, 3857, always_xy=True)

_TILE_CACHE: OrderedDict[tuple, bytes] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_HTTP: httpx.Client | None = None
_HTTP_LOCK = threading.Lock()

LAYER_SPECS = {
    "egib": {
        "label": "Ewidencja gruntów i budynków",
        "minzoom": 16,
        "opacity": 0.95,
        "planning": False,
    },
    "adresy": {
        "label": "Adresy i ulice",
        "minzoom": 14,
        "opacity": 1.0,
        "planning": False,
    },
    "pog": {
        "label": "Plany ogólne gmin – uchwalone",
        "minzoom": 11,
        "opacity": 0.62,
        "planning": True,
    },
    "mpzp": {
        "label": "Plany zagospodarowania",
        "minzoom": 12,
        "opacity": 0.62,
        "planning": True,
    },
}


def tile_bounds_3857(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    if z < 0 or z > 22:
        raise ValueError("Nieobsługiwany poziom powiększenia.")
    n = 2 ** z
    if x < 0 or y < 0 or x >= n or y >= n:
        raise ValueError("Kafelek poza zakresem.")
    size = (2 * ORIGIN) / n
    minx = -ORIGIN + x * size
    maxx = minx + size
    maxy = ORIGIN - y * size
    miny = maxy - size
    return (minx, miny, maxx, maxy)


def reproject_bbox(
    bounds: tuple[float, float, float, float],
    transformer: Transformer,
    *,
    pad_ratio: float = 0.02,
) -> tuple[float, float, float, float]:
    minx, miny, maxx, maxy = bounds
    corners = ((minx, miny), (minx, maxy), (maxx, miny), (maxx, maxy))
    xs = []
    ys = []
    for x, y in corners:
        xx, yy = transformer.transform(x, y)
        xs.append(xx)
        ys.append(yy)
    out = (min(xs), min(ys), max(xs), max(ys))
    if pad_ratio:
        dx = (out[2] - out[0]) * pad_ratio
        dy = (out[3] - out[1]) * pad_ratio
        out = (out[0] - dx, out[1] - dy, out[2] + dx, out[3] + dy)
    return out


def map_layers_for_gmina(gmina_teryt: str | None) -> dict:
    discovered = discover_gmina_services(gmina_teryt) if gmina_teryt else {
        "gmina_teryt": None,
        "emuia": {"available": False},
        "mpzp": {"available": False},
        "pog": {"available": False},
    }
    layers = []
    for layer_id, spec in LAYER_SPECS.items():
        source = _resolve_source(layer_id, discovered)
        layers.append(
            {
                "id": layer_id,
                "label": spec["label"],
                "minzoom": spec["minzoom"],
                "opacity": spec["opacity"],
                "planning": spec["planning"],
                "available": source is not None,
                "municipal": bool(source and source.get("municipal")),
                "source_name": None if source is None else source.get("name"),
                "tiles": f"/api/map/tiles/{layer_id}/{{z}}/{{x}}/{{y}}.png"
                + (f"?gmina={gmina_teryt}" if gmina_teryt else ""),
            }
        )
    return {
        "gmina_teryt": gmina_teryt,
        "discovered": {
            "emuia": discovered.get("emuia"),
            "mpzp": discovered.get("mpzp"),
            "pog": discovered.get("pog"),
        },
        "layers": layers,
        "note": (
            "EGiB rysuje się przy dużym zbliżeniu. Plan ogólny gminy jest pobierany "
            "z usługi gminnej, gdy jest w EZiUDP; inaczej z usługi krajowej GUGiK."
        ),
    }


def render_tile(layer_id: str, z: int, x: int, y: int, gmina_teryt: str | None) -> bytes:
    if layer_id not in LAYER_SPECS:
        raise KeyError(layer_id)
    key = (layer_id, z, x, y, gmina_teryt or "")
    cached = _cache_get(key)
    if cached is not None:
        return cached
    bounds = tile_bounds_3857(z, x, y)
    discovered = discover_gmina_services(gmina_teryt) if gmina_teryt else {}
    source = _resolve_source(layer_id, discovered)
    if source is None:
        png = transparent_png()
        _cache_put(key, png)
        return png
    try:
        png = _fetch_and_warp(source, bounds)
    except Exception as exc:
        log.info("Kafelek %s %s/%s/%s niedostępny: %s", layer_id, z, x, y, exc)
        png = transparent_png()
    _cache_put(key, png)
    return png


def transparent_png(size: int = TILE_SIZE) -> bytes:
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def make_white_transparent(image: Image.Image, *, threshold: int = WHITE_MIN) -> Image.Image:
    rgba = image.convert("RGBA")
    pixels = rgba.load()
    width, height = rgba.size
    for y in range(height):
        for x in range(width):
            r, g, b, a = pixels[x, y]
            if a == 0:
                continue
            if r >= threshold and g >= threshold and b >= threshold:
                pixels[x, y] = (r, g, b, 0)
    return rgba


def warp_2180_image_to_3857_tile(
    source: Image.Image,
    source_bounds_2180: tuple[float, float, float, float],
    tile_bounds: tuple[float, float, float, float],
    *,
    size: int = TILE_SIZE,
) -> Image.Image:
    """Próbkuje obraz WMS w EPSG:2180 do kafelka MapLibre w EPSG:3857."""
    src = source.convert("RGBA")
    sw, sh = src.size
    src_px = src.load()
    minx, miny, maxx, maxy = source_bounds_2180
    tminx, tminy, tmaxx, tmaxy = tile_bounds
    dest = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    dst_px = dest.load()
    dx = (tmaxx - tminx) / size
    dy = (tmaxy - tminy) / size
    sx = (maxx - minx) / max(sw - 1, 1)
    sy = (maxy - miny) / max(sh - 1, 1)
    for row in range(size):
        y3857 = tmaxy - (row + 0.5) * dy
        for col in range(size):
            x3857 = tminx + (col + 0.5) * dx
            x2180, y2180 = TO_2180.transform(x3857, y3857)
            if x2180 < minx or x2180 > maxx or y2180 < miny or y2180 > maxy:
                continue
            px = (x2180 - minx) / sx
            py = (maxy - y2180) / sy
            dst_px[col, row] = _sample_bilinear(src_px, sw, sh, px, py)
    return dest


def _sample_bilinear(pixels, width: int, height: int, x: float, y: float) -> tuple[int, int, int, int]:
    if x < 0 or y < 0 or x > width - 1 or y > height - 1:
        return (0, 0, 0, 0)
    x0 = int(math.floor(x))
    y0 = int(math.floor(y))
    x1 = min(x0 + 1, width - 1)
    y1 = min(y0 + 1, height - 1)
    wx = x - x0
    wy = y - y0
    c00 = pixels[x0, y0]
    c10 = pixels[x1, y0]
    c01 = pixels[x0, y1]
    c11 = pixels[x1, y1]
    out = []
    for i in range(4):
        top = c00[i] * (1 - wx) + c10[i] * wx
        bot = c01[i] * (1 - wx) + c11[i] * wx
        out.append(int(round(top * (1 - wy) + bot * wy)))
    return tuple(out)  # type: ignore[return-value]


def _fetch_and_warp(source: dict, tile_bounds: tuple[float, float, float, float]) -> bytes:
    if source.get("crs") == "EPSG:3857":
        raw = _get_map(source, tile_bounds, TILE_SIZE, TILE_SIZE, "EPSG:3857")
        image = Image.open(io.BytesIO(raw))
        if source.get("punch_white"):
            image = make_white_transparent(image)
        else:
            image = image.convert("RGBA")
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()

    source_bounds = reproject_bbox(tile_bounds, TO_2180, pad_ratio=0.04)
    raw = _get_map(source, source_bounds, 512, 512, "EPSG:2180")
    image = Image.open(io.BytesIO(raw))
    if source.get("punch_white", True):
        image = make_white_transparent(image)
    else:
        image = image.convert("RGBA")
    warped = warp_2180_image_to_3857_tile(image, source_bounds, tile_bounds)
    buf = io.BytesIO()
    warped.save(buf, format="PNG")
    return buf.getvalue()


def _get_map(
    source: dict,
    bounds: tuple[float, float, float, float],
    width: int,
    height: int,
    srs: str,
) -> bytes:
    params = {
        "SERVICE": "WMS",
        "VERSION": "1.1.1",
        "REQUEST": "GetMap",
        "LAYERS": source["layers"],
        "STYLES": "",
        "SRS": srs,
        "BBOX": ",".join(f"{value:.3f}" for value in bounds),
        "WIDTH": str(width),
        "HEIGHT": str(height),
        "FORMAT": "image/png",
        "TRANSPARENT": "TRUE",
    }
    response = _http().get(source["url"], params=params, timeout=max(HTTP_TIMEOUT, 30))
    response.raise_for_status()
    content_type = (response.headers.get("content-type") or "").lower()
    if "image" not in content_type and not response.content.startswith(b"\x89PNG"):
        raise RuntimeError(f"WMS nie zwrócił obrazu ({content_type or 'brak typu'}).")
    return response.content


def _resolve_source(layer_id: str, discovered: dict) -> dict | None:
    if layer_id == "egib":
        return {
            "url": KIEG_WMS,
            "layers": "dzialki,numery_dzialek,budynki",
            "crs": "EPSG:3857",
            "municipal": False,
            "punch_white": False,
            "name": "GUGiK KIEG",
        }
    if layer_id == "adresy":
        emu = (discovered or {}).get("emuia") or {}
        if emu.get("wms"):
            return {
                "url": emu["wms"],
                "layers": "ulice,punkty_adresowe",
                "crs": "EPSG:2180",
                "municipal": True,
                "punch_white": True,
                "name": emu.get("name") or "EMUiA gminy",
            }
        return {
            "url": KINA_WMS,
            "layers": "A08_Ulice,A07_Punkty_adresowe",
            "crs": "EPSG:3857",
            "municipal": False,
            "punch_white": False,
            "name": "GUGiK KINA",
        }
    if layer_id == "mpzp":
        mpzp = (discovered or {}).get("mpzp") or {}
        if mpzp.get("wms"):
            return {
                "url": mpzp["wms"],
                "layers": "app.RysunkiAktuPlanowania.MPZP,str,gra",
                "crs": "EPSG:3857",
                "municipal": True,
                "punch_white": True,
                "name": mpzp.get("name") or "MPZP gminy",
            }
        return {
            "url": KIMPZP_WMS,
            "layers": "raster,wektor-str,plany_granice",
            "crs": "EPSG:3857",
            "municipal": False,
            "punch_white": True,
            "name": "GUGiK KIMPZP",
        }
    if layer_id == "pog":
        pog = (discovered or {}).get("pog") or {}
        if pog.get("wms"):
            return {
                "url": pog["wms"],
                "layers": "app.StrefaPlanistyczna,app.StrefaPlanistyczna-etykiety,app.ObszarUzupelnieniaZabudowy",
                "crs": "EPSG:2180",
                "municipal": True,
                "punch_white": True,
                "name": pog.get("name") or "POG gminy",
            }
        return {
            "url": PLAN_OGOLNY_WMS,
            "layers": "strefaPlanistyczna,obszarUzupelnieniaZabudowy",
            "crs": "EPSG:3857",
            "municipal": False,
            "punch_white": True,
            "name": "GUGiK PlanyOgolneGmin",
        }
    return None


def _http() -> httpx.Client:
    global _HTTP
    with _HTTP_LOCK:
        if _HTTP is None:
            _HTTP = httpx.Client(
                timeout=max(HTTP_TIMEOUT, 30),
                follow_redirects=True,
                headers={"User-Agent": USER_AGENT, "Accept": "image/png,image/*,*/*"},
            )
        return _HTTP


def _cache_get(key: tuple) -> bytes | None:
    with _CACHE_LOCK:
        value = _TILE_CACHE.get(key)
        if value is None:
            return None
        _TILE_CACHE.move_to_end(key)
        return value


def _cache_put(key: tuple, value: bytes) -> None:
    with _CACHE_LOCK:
        _TILE_CACHE[key] = value
        _TILE_CACHE.move_to_end(key)
        while len(_TILE_CACHE) > CACHE_LIMIT:
            _TILE_CACHE.popitem(last=False)
