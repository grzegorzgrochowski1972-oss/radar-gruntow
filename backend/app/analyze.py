"""Składa kartę działki z usług, które naprawdę odpowiedziały."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

from shapely import wkt
from shapely.ops import transform

from app.config import NEIGHBOR_RADIUS_M, RCN_MONTHS, RCN_RADIUS_M, ROAD_TOUCH_M
from app.geometry import assess_vectors, as_multipolygon, shape_metrics
from app.parsers import interpret_mpzp, interpret_plan_gml
from app.services import (
    TO_4326,
    centroid_wgs,
    client,
    fetch_flood_points,
    fetch_kieg,
    fetch_kiut,
    fetch_kowr,
    fetch_mpzp,
    fetch_natura,
    fetch_osm,
    fetch_parcel,
    fetch_plan_ogolny,
    fetch_rcn,
    kiut_note,
    osm_to_metric,
    sample_lonlat,
    to_geojson,
)
from app.flip import estimate_subdivision, flip_account, parcel_verdict
from app.valuation import build_valuation, group_transactions

log = logging.getLogger(__name__)

GEOPORTAL = "https://mapy.geoportal.gov.pl/imap/Imgp_2.html?identifyParcel="


class AnalysisError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def lookup(query: str | None = None, lon: float | None = None, lat: float | None = None) -> dict:
    """Albo pełny raport, albo lista kandydatów gdy nazwa obrębu pasuje do wielu działek."""
    with client() as http:
        try:
            found = fetch_parcel(http, query=query, lon=lon, lat=lat)
        except LookupError as exc:
            raise AnalysisError(str(exc), 404) from exc
        except ValueError as exc:
            raise AnalysisError(str(exc), 400) from exc
        except Exception as exc:
            raise AnalysisError(f"ULDK nie odpowiedziało: {exc}", 502) from exc
        if "candidates" in found:
            return {"candidates": found["candidates"]}
        return _build(http, found["parcel"])


def _build(http, raw: dict) -> dict:
    if not raw.get("geom_wkt"):
        raise AnalysisError("ULDK nie zwróciło geometrii działki.", 502)
    try:
        geom = as_multipolygon(wkt.loads(raw["geom_wkt"]))
    except Exception as exc:
        raise AnalysisError(f"Nie da się odczytać geometrii z ULDK: {exc}", 502) from exc
    if not geom.is_valid:
        geom = as_multipolygon(geom.buffer(0))

    metrics = shape_metrics(geom)
    centroid = geom.centroid
    lon, lat = centroid_wgs(geom)
    geom_4326 = transform(TO_4326.transform, geom)
    sources = [
        {
            "id": "uldk",
            "name": "GUGiK ULDK",
            "status": "ok",
            "detail": "Identyfikator, obręb i geometria działki w układzie EPSG:2180.",
        }
    ]

    jobs = {
        "kieg": lambda: fetch_kieg(http, centroid.x, centroid.y),
        "mpzp": lambda: fetch_mpzp(http, centroid.x, centroid.y),
        "plan": lambda: fetch_plan_ogolny(http, centroid.x, centroid.y),
        "kiut": lambda: fetch_kiut(http, centroid.x, centroid.y),
        "kowr": lambda: fetch_kowr(http, centroid.x, centroid.y),
        "flood": lambda: fetch_flood_points(http, sample_lonlat(geom_4326)),
        "natura": lambda: fetch_natura(http, geom_4326),
        "osm": lambda: fetch_osm(http, lat, lon),
        "rcn": lambda: fetch_rcn(http, geom),
    }
    results = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {name: pool.submit(_guard, fn) for name, fn in jobs.items()}
        for name, future in futures.items():
            results[name] = future.result()

    soil, soil_source = _soil(results["kieg"])
    sources.append(soil_source)
    mpzp, mpzp_source = _mpzp(results["mpzp"])
    sources.append(mpzp_source)
    plan, plan_source = _plan(results["plan"])
    sources.append(plan_source)
    utilities, kiut_source = _utilities(results["kiut"])
    sources.append(kiut_source)
    kowr, kowr_source = _kowr(results["kowr"])
    sources.append(kowr_source)
    flood, flood_source = _unwrap(results["flood"], "flood", "ISOK — powódź rzeczna")
    sources.append(flood_source)
    natura, natura_source = _unwrap(results["natura"], "natura", "GDOŚ — Natura 2000")
    sources.append(natura_source)
    road, neighbors, power, osm_source = _osm(results["osm"], geom)
    sources.append(osm_source)
    utilities["dist_to_power_m"] = power["dist_to_power_m"]
    utilities["power_source"] = power["source"]
    utilities["power_note"] = power["note"]

    valuation, rcn_source = _valuation(results["rcn"], geom, soil)
    sources.append(rcn_source)

    area_for_filters = soil.get("area_m2") or metrics["area_m2"]
    report = {
        "teryt": raw.get("teryt") or "",
        "voivodeship": raw.get("voivodeship") or "",
        "county": raw.get("county") or "",
        "commune": raw.get("commune") or "",
        "precinct": raw.get("region") or "",
        "parcel_number": raw.get("parcel") or "",
        "geoportal_url": GEOPORTAL + (raw.get("teryt") or ""),
        "centroid": {"lon": round(lon, 6), "lat": round(lat, 6)},
        "area": {
            "ewid_m2": soil.get("area_m2"),
            "ewid_ha": soil.get("area_ha"),
            "geom_m2": metrics["area_m2"],
            "registry_group": soil.get("registry_group"),
        },
        "shape": {
            "compactness": metrics["compactness"],
            "compactness_label": metrics["compactness_label"],
            "min_width_m": metrics["min_width_m"],
            "max_length_m": metrics["max_length_m"],
            "perimeter_m": metrics["perimeter_m"],
            "width_label": metrics["width_label"],
        },
        "soil": {
            "raw": soil.get("raw"),
            "tokens": soil.get("tokens") or [],
            "classes": soil.get("classes") or [],
            "use": soil.get("use"),
            "has_protected_soil_1_3": soil.get("has_protected_soil_1_3"),
        },
        "mpzp": mpzp,
        "plan_ogolny": plan,
        "road": road,
        "neighbors": neighbors,
        "utilities": utilities,
        "flood": flood,
        "natura": natura,
        "kowr": kowr,
        "valuation": valuation,
        "geojson": to_geojson(
            geom,
            {"teryt": raw.get("teryt"), "precinct": raw.get("region"), "parcel": raw.get("parcel")},
        ),
        "sources": sources,
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "wkt": raw["geom_wkt"],
        "filter_area_m2": area_for_filters,
    }
    report["subdivision"] = estimate_subdivision(
        area_m2=area_for_filters,
        min_width_m=metrics.get("min_width_m"),
        max_length_m=metrics.get("max_length_m"),
    )
    report["flip"] = flip_account(
        purchase_pln=None,
        subdivision=report["subdivision"],
        median_per_m2=valuation.get("median_per_m2"),
        valuation_ready=bool(valuation.get("ready")),
    )
    report["verdict"] = parcel_verdict(report)
    return report


def summary_from_report(report: dict) -> dict:
    valuation = report.get("valuation") or {}
    return {
        "teryt": report["teryt"],
        "voivodeship": report.get("voivodeship"),
        "county": report.get("county"),
        "commune": report.get("commune"),
        "precinct": report.get("precinct"),
        "parcel_number": report.get("parcel_number"),
        "area_m2": report.get("filter_area_m2"),
        "has_mpzp": (report.get("mpzp") or {}).get("has_mpzp"),
        "has_protected_soil": (report.get("soil") or {}).get("has_protected_soil_1_3"),
        "direct_public_road_access": (report.get("road") or {}).get("direct_public_road_access"),
        "neighbors_100m": (report.get("neighbors") or {}).get("count"),
        "rcn_median_per_m2": valuation.get("median_per_m2") if valuation.get("ready") else None,
    }


def _guard(fn):
    try:
        return {"ok": True, "value": fn()}
    except Exception as exc:
        log.info("Źródło niedostępne: %s", exc)
        return {"ok": False, "error": str(exc)}


def _soil(result: dict) -> tuple[dict, dict]:
    if not result["ok"]:
        return (
            {"has_protected_soil_1_3": None, "tokens": [], "classes": []},
            {"id": "kieg", "name": "KIEG — klasoużytki", "status": "error", "detail": result["error"]},
        )
    value = result["value"]
    if not value.get("ok"):
        return (
            {"has_protected_soil_1_3": None, "tokens": [], "classes": []},
            {
                "id": "kieg",
                "name": "KIEG — klasoużytki",
                "status": "empty",
                "detail": value.get("error") or "Brak konturu w odpowiedzi.",
            },
        )
    return value, {
        "id": "kieg",
        "name": "KIEG — klasoużytki",
        "status": "ok",
        "detail": "Oznaczenie konturu i powierzchnia ewidencyjna z integracji EGiB.",
    }


def _mpzp(result: dict) -> tuple[dict, dict]:
    if not result["ok"]:
        payload = {"has_mpzp": None, "symbol": None, "note": "KIMPZP nie odpowiedziało."}
        return payload, {"id": "mpzp", "name": "KIMPZP — MPZP", "status": "error", "detail": result["error"]}
    payload = interpret_mpzp(result["value"])
    status = "ok" if payload["has_mpzp"] is not None else "error"
    return payload, {"id": "mpzp", "name": "KIMPZP — MPZP", "status": status, "detail": payload["note"]}


def _plan(result: dict) -> tuple[dict, dict]:
    if not result["ok"]:
        payload = {
            "in_ouz": None,
            "symbol": None,
            "status": "brak_danych",
            "note": "Usługa planów ogólnych nie odpowiedziała.",
        }
        return payload, {
            "id": "plan_ogolny",
            "name": "GUGiK — plany ogólne",
            "status": "error",
            "detail": result["error"],
        }
    strefa, ouz = result["value"]
    payload = interpret_plan_gml(strefa, ouz)
    status = "ok" if payload["status"] != "brak_danych" else "empty"
    return payload, {
        "id": "plan_ogolny",
        "name": "GUGiK — plany ogólne",
        "status": status,
        "detail": payload["note"],
    }


def _utilities(result: dict) -> tuple[dict, dict]:
    if not result["ok"]:
        note = kiut_note(None)
        note["note"] = f"KIUT nie odpowiedziało: {result['error']}"
        return note, {"id": "kiut", "name": "KIUT / GESUT", "status": "error", "detail": result["error"]}
    note = kiut_note(result["value"])
    status = "ok" if note["kiut_at_point"] is not None else "error"
    return note, {"id": "kiut", "name": "KIUT / GESUT", "status": status, "detail": note["note"]}


def _kowr(result: dict) -> tuple[dict, dict]:
    if not result["ok"]:
        payload = {"value": None, "note": "Warstwa działek KOWR nie odpowiedziała."}
        return payload, {"id": "kowr", "name": "KOWR — zasób", "status": "error", "detail": result["error"]}
    from app.parsers import gml_feature_hit

    hit = gml_feature_hit(result["value"])
    if hit is None:
        payload = {"value": None, "note": "Warstwa działek KOWR zwróciła nieczytelną odpowiedź."}
        status = "error"
    elif hit:
        payload = {
            "value": True,
            "note": "Punkt środkowy wpada w warstwę działek zasobu KOWR. To nie jest ogłoszenie przetargu.",
        }
        status = "ok"
    else:
        payload = {
            "value": False,
            "note": "Działki nie ma w warstwie zasobu KOWR publikowanej przez GUGiK.",
        }
        status = "ok"
    return payload, {"id": "kowr", "name": "KOWR — zasób", "status": status, "detail": payload["note"]}


def _unwrap(result: dict, source_id: str, name: str) -> tuple[dict, dict]:
    if not result["ok"]:
        payload = {"value": None, "note": f"{name} nie odpowiedziało."}
        return payload, {"id": source_id, "name": name, "status": "error", "detail": result["error"]}
    payload = result["value"]
    if payload.get("value") is None:
        status = "empty"
    else:
        status = "ok"
    return payload, {"id": source_id, "name": name, "status": status, "detail": payload.get("note") or ""}


def _osm(result: dict, geom) -> tuple[dict, dict, dict, dict]:
    empty_road = {
        "direct_public_road_access": None,
        "dist_to_public_road_m": None,
        "nearest_public_road": None,
        "nearest_other_way": None,
        "source": "OpenStreetMap",
        "note": "Nie pobrano dróg z OSM.",
    }
    empty_neighbors = {
        "count": None,
        "radius_m": NEIGHBOR_RADIUS_M,
        "source": "OpenStreetMap",
        "note": "Nie pobrano budynków z OSM.",
    }
    empty_power = {
        "dist_to_power_m": None,
        "source": None,
        "note": "Brak danych o linii energetycznej.",
    }
    if not result["ok"]:
        empty_road["note"] = f"OpenStreetMap nie odpowiedziało: {result['error']}"
        empty_neighbors["note"] = empty_road["note"]
        return empty_road, empty_neighbors, empty_power, {
            "id": "osm",
            "name": "OpenStreetMap",
            "status": "error",
            "detail": result["error"],
        }
    payload, error = result["value"]
    if payload is None:
        empty_road["note"] = f"OpenStreetMap nie zwróciło danych ({error})."
        empty_neighbors["note"] = empty_road["note"]
        return empty_road, empty_neighbors, empty_power, {
            "id": "osm",
            "name": "OpenStreetMap",
            "status": "error",
            "detail": error or "pusta odpowiedź",
        }
    metric = osm_to_metric(payload)
    access = assess_vectors(
        geom,
        metric["roads"],
        metric["buildings"],
        metric["power"],
        road_touch_m=ROAD_TOUCH_M,
        neighbor_radius_m=NEIGHBOR_RADIUS_M,
    )
    radius_m = int(payload.get("search_radius_m") or 900)
    if access["direct_public_road_access"] is None:
        road_note = (
            f"W oknie OSM (ok. {radius_m} m od środka działki) nie ma drogi "
            "o klasie publicznej: krajowej, wojewódzkiej, powiatowej ani gminnej w tagach OSM. "
            "To przybliżenie osi jezdni, nie rejestr dróg publicznych."
        )
        direct = False
    else:
        direct = access["direct_public_road_access"]
        touched = "styka się z osią drogi w buforze 15 m" if direct else "nie styka się z osią drogi (próg 15 m)"
        road_note = (
            f"Działka {touched}. Źródło: osie dróg OpenStreetMap, nie ewidencja dróg publicznych "
            "i nie BDOT10k. Próg 15 m uwzględnia to, że w danych jest oś jezdni, a nie krawędź pasa."
        )
    road = {
        "direct_public_road_access": direct,
        "dist_to_public_road_m": access["dist_to_public_road_m"],
        "nearest_public_road": access["nearest_public_road"],
        "nearest_other_way": access["nearest_other_way"],
        "source": "OpenStreetMap",
        "note": road_note,
    }
    neighbors = {
        "count": access["neighbors_with_buildings_100m"],
        "radius_m": NEIGHBOR_RADIUS_M,
        "source": "OpenStreetMap",
        "note": (
            "Liczba obrysów budynków z OSM, których odległość od granicy działki nie przekracza 100 m. "
            "To nie jest BDOT10k."
        ),
    }
    if access["dist_to_power_m"] is None:
        power_note = (
            f"W oknie OSM (ok. {radius_m} m od środka) nie ma linii power=line, minor_line ani cable. "
            "To nie jest pomiar do sieci GESUT — przyłącze niskiego napięcia często nie jest w OSM."
        )
    else:
        power_note = (
            "Odległość do najbliższej linii energetycznej narysowanej w OSM. "
            "To nie zastępuje GESUT ani warunków przyłączenia."
        )
    power = {
        "dist_to_power_m": access["dist_to_power_m"],
        "source": "OpenStreetMap",
        "note": power_note,
    }
    detail = (
        f"Budynki: {len(metric['buildings'])}, osie dróg: {len(metric['roads'])}, "
        f"linie energetyczne: {len(metric['power'])}."
    )
    return road, neighbors, power, {
        "id": "osm",
        "name": "OpenStreetMap",
        "status": "ok",
        "detail": detail,
    }


def _valuation(result: dict, geom, soil: dict) -> tuple[dict, dict]:
    area = soil.get("area_m2") or None
    area_source = "powierzchnia ewidencyjna z KIEG"
    if area is None:
        area = float(geom.area)
        area_source = "powierzchnia z geometrii ULDK, bo KIEG nie podał hektarów"
    if not result["ok"]:
        valuation = build_valuation([], area_m2=area, area_source=area_source, today=date.today(), months=RCN_MONTHS, radius_m=RCN_RADIUS_M)
        valuation["ready"] = False
        valuation["empty_note"] = f"Nie pobrano RCN: {result['error']}"
        return valuation, {"id": "rcn", "name": "RCN — ceny transakcyjne", "status": "error", "detail": result["error"]}
    features, error = result["value"]
    if not features and error:
        valuation = build_valuation([], area_m2=area, area_source=area_source, today=date.today(), months=RCN_MONTHS, radius_m=RCN_RADIUS_M)
        valuation["ready"] = False
        valuation["empty_note"] = f"Nie pobrano RCN: {error}"
        return valuation, {"id": "rcn", "name": "RCN — ceny transakcyjne", "status": "error", "detail": error}
    deals = group_transactions(features, geom, RCN_RADIUS_M)
    valuation = build_valuation(
        deals,
        area_m2=area,
        area_source=area_source,
        today=date.today(),
        months=RCN_MONTHS,
        radius_m=RCN_RADIUS_M,
    )
    detail = (
        f"Pobrano {len(features)} rekordów działek z WFS, po złożeniu transakcji "
        f"w promieniu {int(RCN_RADIUS_M)} m zostało {len(deals)}. "
        "Oś współrzędnych usługi jest zamieniona względem ULDK i jest poprawiana przed liczeniem odległości."
    )
    return valuation, {"id": "rcn", "name": "RCN — ceny transakcyjne", "status": "ok", "detail": detail}
