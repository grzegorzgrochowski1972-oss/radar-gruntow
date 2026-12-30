"""Uzbrojenie terenu z KIUT. Usługa jest WMS, więc przebieg czyta się z rysunku warstwy."""

from __future__ import annotations

import io
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from PIL import Image
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry

from app.config import HTTP_TIMEOUT, KIUT_WMS, USER_AGENT

log = logging.getLogger(__name__)

NETWORKS = (
    ("power", "przewod_elektroenergetyczny", "elektroenergetyczna", (220, 0, 0)),
    ("water", "przewod_wodociagowy", "wodociągowa", (0, 0, 220)),
    ("gas", "przewod_gazowy", "gazowa", (191, 191, 0)),
    ("sewer", "przewod_kanalizacyjny", "kanalizacyjna", (128, 51, 0)),
    ("heat", "przewod_cieplowniczy", "ciepłownicza", (180, 0, 180)),
    ("telecom", "przewod_telekomunikacyjny", "telekomunikacyjna", (255, 128, 0)),
    ("special", "przewod_specjalny", "specjalna", (80, 80, 80)),
    ("unknown", "przewod_niezidentyfikowany", "niezidentyfikowana", (40, 40, 40)),
)

STATUS_LABELS = {
    "crosses": "przecina działkę",
    "boundary": "wzdłuż granicy, do 5 m",
    "nearby": "w pobliżu, do 100 m",
    "none": "nie znaleziono w promieniu 100 m",
    "unavailable": "dane niedostępne",
}

DISCLAIMER = (
    "Dane GESUT z usługi KIUT mają charakter informacyjny i nie są mapą do celów projektowych."
)

BUFFER_M = 100.0
BOUNDARY_M = 5.0
PIXEL_M = 1.0


def analyze_gesut(http: httpx.Client, parcel: BaseGeometry) -> dict:
    """Obecność sieci z osobnych warstw WMS KIUT. Brak odpowiedzi nie przerywa analizy."""
    empty = {
        "available": False,
        "source": "KIUT / GESUT",
        "method": "WMS GetMap, osobna warstwa dla każdego rodzaju sieci",
        "note": "Usługa KIUT nie odpowiedziała. Uzbrojenie terenu: brak danych.",
        "disclaimer": DISCLAIMER,
        "networks": {},
    }
    if parcel is None or parcel.is_empty:
        empty["note"] = "Brak geometrii działki, więc uzbrojenia nie sprawdzono."
        return empty
    bounds = _bounds(parcel, BUFFER_M)
    width, height = _image_size(bounds)
    networks = {}
    errors = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {
            key: pool.submit(_layer_hits, http, layer, bounds, width, height)
            for key, layer, _label, _color in NETWORKS
        }
        for key, layer, label, color in NETWORKS:
            try:
                hits = futures[key].result()
            except Exception as exc:
                log.info("Warstwa KIUT %s niedostępna: %s", layer, exc)
                errors += 1
                networks[key] = {
                    "label": label,
                    "status": "unavailable",
                    "distance_m": None,
                    "attributes": None,
                    "color": list(color),
                }
                continue
            networks[key] = _classify(parcel, hits, label, color)
            if networks[key]["status"] in {"crosses", "boundary", "nearby"} and hits:
                networks[key]["attributes"] = _attributes(http, layer, bounds, width, height, hits, parcel)
    if errors == len(NETWORKS):
        return empty
    found = [item["label"] for item in networks.values() if item["status"] in {"crosses", "boundary", "nearby"}]
    note = (
        "Uzbrojenie odczytano z rysunku warstw KIUT, bo usługa nie udostępnia geometrii wektorowej. "
        + ("Widać sieci: " + ", ".join(found) + "." if found else "W promieniu 100 m nie widać przewodów na warstwach KIUT.")
    )
    return {
        "available": True,
        "source": "KIUT / GESUT",
        "method": "WMS GetMap, osobna warstwa dla każdego rodzaju sieci; atrybuty z GetFeatureInfo",
        "note": note,
        "disclaimer": DISCLAIMER,
        "networks": networks,
        "bounds": list(bounds),
    }


def classify_layer_image(
    image: Image.Image,
    parcel: BaseGeometry,
    bounds: tuple[float, float, float, float],
) -> dict:
    """Klasyfikacja gotowego rysunku jednej warstwy. Używane w testach i przy analizie."""
    hits = _opaque_points(image, bounds)
    return {"hits": hits, **_classify(parcel, hits, "", (0, 0, 0))}


def fetch_network_overlay(
    http: httpx.Client,
    bounds: tuple[float, float, float, float],
    size: tuple[int, int],
) -> Image.Image | None:
    """Składa przezroczyste warstwy KIUT do nałożenia na mapę PDF."""
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    any_layer = False
    for _key, layer, _label, _color in NETWORKS:
        try:
            image = _get_map(http, layer, bounds, size[0], size[1])
        except Exception as exc:
            log.info("Nakładka KIUT %s pominięta: %s", layer, exc)
            continue
        if image is None:
            continue
        canvas = Image.alpha_composite(canvas, image.convert("RGBA").resize(size, Image.Resampling.NEAREST))
        any_layer = True
    return canvas if any_layer else None


def _layer_hits(http, layer, bounds, width, height) -> list[tuple[float, float, int, int]]:
    image = _get_map(http, layer, bounds, width, height)
    if image is None:
        raise RuntimeError("pusta mapa KIUT")
    return _opaque_points(image, bounds)


def _get_map(http, layer, bounds, width, height) -> Image.Image | None:
    minx, miny, maxx, maxy = bounds
    params = {
        "SERVICE": "WMS",
        "VERSION": "1.1.1",
        "REQUEST": "GetMap",
        "LAYERS": layer,
        "STYLES": "",
        "SRS": "EPSG:2180",
        "BBOX": f"{minx},{miny},{maxx},{maxy}",
        "WIDTH": str(width),
        "HEIGHT": str(height),
        "FORMAT": "image/png",
        "TRANSPARENT": "TRUE",
    }
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            response = http.get(KIUT_WMS, params=params, timeout=min(max(HTTP_TIMEOUT, 8), 20))
            response.raise_for_status()
            if "image" not in (response.headers.get("content-type") or ""):
                raise RuntimeError("KIUT nie zwrócił obrazu")
            return Image.open(io.BytesIO(response.content)).convert("RGBA")
        except Exception as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.4 * (2 ** attempt))
    assert last_exc is not None
    raise last_exc


def _opaque_points(image: Image.Image, bounds) -> list[tuple[float, float, int, int]]:
    minx, miny, maxx, maxy = bounds
    width, height = image.size
    hits = []
    pixels = image.load()
    step = 1
    for py in range(0, height, step):
        for px in range(0, width, step):
            if pixels[px, py][3] < 40:
                continue
            x = minx + (px + 0.5) / width * (maxx - minx)
            y = maxy - (py + 0.5) / height * (maxy - miny)
            hits.append((x, y, px, py))
    return hits


def _classify(parcel: BaseGeometry, hits: list, label: str, color: tuple) -> dict:
    if not hits:
        return {
            "label": label,
            "status": "none",
            "distance_m": None,
            "attributes": None,
            "color": list(color),
        }
    distances = [parcel.distance(Point(x, y)) for x, y, _px, _py in hits]
    nearest = min(distances)
    if nearest <= 1.2:
        status = "crosses"
    elif nearest <= BOUNDARY_M:
        status = "boundary"
    elif nearest <= BUFFER_M:
        status = "nearby"
    else:
        status = "none"
    return {
        "label": label,
        "status": status,
        "distance_m": round(nearest, 1),
        "attributes": None,
        "color": list(color),
    }


def _attributes(http, layer, bounds, width, height, hits, parcel) -> dict | None:
    nearest = min(hits, key=lambda item: parcel.distance(Point(item[0], item[1])))
    minx, miny, maxx, maxy = bounds
    params = {
        "SERVICE": "WMS",
        "VERSION": "1.1.1",
        "REQUEST": "GetFeatureInfo",
        "LAYERS": layer,
        "QUERY_LAYERS": layer,
        "SRS": "EPSG:2180",
        "BBOX": f"{minx},{miny},{maxx},{maxy}",
        "WIDTH": str(width),
        "HEIGHT": str(height),
        "X": str(nearest[2]),
        "Y": str(nearest[3]),
        "INFO_FORMAT": "text/xml",
        "FEATURE_COUNT": "5",
    }
    text = None
    for attempt in range(3):
        try:
            response = http.get(KIUT_WMS, params=params, timeout=12)
            response.raise_for_status()
            text = response.text
            break
        except Exception as exc:
            log.info("Atrybuty KIUT, próba %s: %s", attempt + 1, exc)
            if attempt < 2:
                time.sleep(0.4 * (2 ** attempt))
    if text is None:
        return None
    plain = re.sub(r"<[^>]+>", " ", text)
    labels = re.findall(r"\b(eNN|eN|eS|eW|wo\d+|g[A-Za-z]?\d+|k[A-Za-z]?\d+)\b", plain)
    label = labels[0] if labels else None
    if not label and not any(code in text for code in ("SUEP", "SUWP", "SUGP", "SUKP", "GESUT")):
        return None
    return {"label": label, "summary": _label_summary(label)}


def _label_summary(label: str | None) -> str | None:
    if not label:
        return None
    voltage = {"eN": "niskie napięcie", "eS": "średnie napięcie", "eW": "wysokie napięcie", "eNN": "najwyższe napięcie"}
    if label in voltage:
        return voltage[label]
    match = re.fullmatch(r"(wo|g|k|c)[A-Za-z]?(\d+)", label)
    if match:
        return f"średnica {match.group(2)} mm"
    return label


def _bounds(parcel: BaseGeometry, buffer_m: float) -> tuple[float, float, float, float]:
    minx, miny, maxx, maxy = parcel.bounds
    return (minx - buffer_m, miny - buffer_m, maxx + buffer_m, maxy + buffer_m)


def _image_size(bounds) -> tuple[int, int]:
    minx, miny, maxx, maxy = bounds
    width = max(32, min(900, int(round((maxx - minx) / PIXEL_M))))
    height = max(32, min(900, int(round((maxy - miny) / PIXEL_M))))
    return width, height
