"""Składa kartę działki z usług, które naprawdę odpowiedziały."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

from shapely import wkt
from shapely.ops import transform

from app.config import NEIGHBOR_RADIUS_M, RCN_MONTHS, RCN_RADIUS_M, ROAD_TOUCH_M
from app.gesut import DISCLAIMER as GESUT_DISCLAIMER
from app.gesut import analyze_gesut
from app.geometry import assess_vectors, as_multipolygon, shape_metrics
from app.parsers import cadastral_area_consistent, interpret_mpzp, interpret_plan_gml
from app.surroundings import analyze_surroundings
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
    fetch_rcn_with_meta,
    kiut_note,
    osm_to_metric,
    sample_lonlat,
    to_geojson,
)
from app.eziudp import discover_gmina_services, gmina_teryt_from_parcel
from app.flip import estimate_subdivision_for_zoning, flip_account, parcel_verdict
from app.valuation import build_valuation, customer_headline, group_transactions, zone_valuation, zone_weighted_estimate
from app.zoning import (
    analyze_zoning,
    classify_point_against_zoning,
    fetch_zoning_context,
    serializable_zoning,
    unavailable_zoning,
)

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
            log.warning("ULDK nie odpowiedziało: %s", exc)
            raise AnalysisError(
                "Nie udało się pobrać danych działki. Warto spróbować ponownie za chwilę.",
                502,
            ) from exc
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
        "kieg": lambda: fetch_kieg(http, centroid.x, centroid.y, teryt=raw.get("teryt") or None),
        "mpzp": lambda: fetch_mpzp(http, centroid.x, centroid.y),
        "plan": lambda: fetch_plan_ogolny(http, centroid.x, centroid.y),
        "kiut": lambda: fetch_kiut(http, centroid.x, centroid.y),
        "gesut": lambda: analyze_gesut(http, geom),
        "kowr": lambda: fetch_kowr(http, centroid.x, centroid.y),
        "flood": lambda: fetch_flood_points(http, sample_lonlat(geom_4326)),
        "natura": lambda: fetch_natura(http, geom_4326),
        "osm": lambda: fetch_osm(http, lat, lon),
        "surroundings": lambda: analyze_surroundings(http, geom, lat, lon),
        "rcn": lambda: fetch_rcn_with_meta(http, geom),
        "zoning": lambda: analyze_zoning(geom, parcel_teryt=raw.get("teryt") or "", http=http),
    }
    results = {}
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = {name: pool.submit(_guard, fn) for name, fn in jobs.items()}
        for name, future in futures.items():
            results[name] = future.result()

    soil, soil_source = _soil(results["kieg"])
    soil = _trust_cadastral_area(soil, metrics["area_m2"])
    if soil.get("area_rejected"):
        soil_source = dict(soil_source)
        soil_source["detail"] = (
            (soil_source.get("detail") or "")
            + " Powierzchnia z KIEG odbiega od geometrii ULDK, więc nie jest brana jako powierzchnia całej działki."
        ).strip()
    sources.append(soil_source)
    mpzp, mpzp_source = _mpzp(results["mpzp"])
    sources.append(mpzp_source)
    plan, plan_source = _plan(results["plan"])
    sources.append(plan_source)
    utilities, kiut_source = _utilities(results["kiut"])
    kowr, kowr_source = _kowr(results["kowr"])
    sources.append(kowr_source)
    flood, flood_source = _unwrap(results["flood"], "flood", "ISOK — powódź rzeczna")
    sources.append(flood_source)
    natura, natura_source = _unwrap(results["natura"], "natura", "GDOŚ — Natura 2000")
    sources.append(natura_source)
    road, neighbors, power, osm_source = _osm(results["osm"], geom)
    sources.append(osm_source)
    surroundings = results["surroundings"]["value"] if results["surroundings"].get("ok") else None
    if not isinstance(surroundings, dict):
        surroundings = {
            "available": False,
            "note": "Danych o okolicy z OpenStreetMap nie pobrano.",
            "items": [],
            "heritage": [],
        }
    sources.append(
        {
            "id": "surroundings",
            "name": "OpenStreetMap — okolica",
            "status": (
                "częściowy"
                if surroundings.get("available") and surroundings.get("partial")
                else "ok" if surroundings.get("available") else "error"
            ),
            "detail": "Położenie i okolica: OpenStreetMap contributors, licencja ODbL. Odległości w linii prostej.",
        }
    )
    utilities["dist_to_power_m"] = power["dist_to_power_m"]
    utilities["power_source"] = power["source"]
    utilities["power_note"] = power["note"]
    gesut = results["gesut"]["value"] if results["gesut"].get("ok") else None
    if not isinstance(gesut, dict):
        gesut = {
            "available": False,
            "source": "KIUT / GESUT",
            "note": "Usługa KIUT nie odpowiedziała. Uzbrojenie terenu: brak danych.",
            "disclaimer": GESUT_DISCLAIMER,
            "networks": {},
        }
    utilities["gesut"] = gesut
    if gesut.get("available"):
        utilities["power_note"] = _gesut_power_note(gesut)
        utilities["power_source"] = "KIUT / GESUT"
        utilities["note"] = gesut.get("disclaimer")
        power_net = (gesut.get("networks") or {}).get("power") or {}
        if power_net.get("distance_m") is not None:
            utilities["dist_to_power_m"] = power_net.get("distance_m")
        water_net = (gesut.get("networks") or {}).get("water") or {}
        utilities["dist_to_water_m"] = water_net.get("distance_m")
        kiut_source["detail"] = gesut.get("note") or "Sprawdzono sieci GESUT na całej działce i w promieniu 100 m."
        kiut_source["status"] = "ok"
    else:
        utilities["power_note"] = (
            (power.get("note") or "")
            + " Dane GESUT były niedostępne, więc zdanie o linii energetycznej pochodzi z OpenStreetMap."
        ).strip()
        kiut_source["detail"] = gesut.get("note") or "Sprawdzenie sieci GESUT na działce nie powiodło się."
        kiut_source["status"] = "error"
    sources.append(kiut_source)

    valuation, rcn_source = _valuation(results["rcn"], geom, soil)
    sources.append(rcn_source)
    zoning, zoning_source = _zoning(results["zoning"])
    sources.append(zoning_source)
    zone_rcn = _zone_rcn(http, geom, results["rcn"], zoning, raw.get("teryt") or "")
    _attach_zone_class(valuation, zone_rcn)
    headline = customer_headline(valuation, zone_rcn.get("estimate"))
    if zoning.get("available"):
        mpzp = _mpzp_from_zoning(mpzp, zoning)
        plan = _plan_from_zoning(plan, zoning)

    area_for_filters = soil.get("area_m2") or metrics["area_m2"]
    zoning_public = serializable_zoning(zoning)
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
        "zoning": zoning_public,
        "zone_geojson": zoning_public.get("zone_geojson")
        or {"type": "FeatureCollection", "features": []},
        "zone_rcn": zone_rcn,
        "headline": headline,
        "road": road,
        "neighbors": neighbors,
        "utilities": utilities,
        "flood": flood,
        "natura": natura,
        "kowr": kowr,
        "valuation": valuation,
        "surroundings": surroundings,
        "geojson": to_geojson(
            geom,
            {"teryt": raw.get("teryt"), "precinct": raw.get("region"), "parcel": raw.get("parcel")},
        ),
        "sources": sources,
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "wkt": raw["geom_wkt"],
        "filter_area_m2": area_for_filters,
    }
    report["subdivision"] = estimate_subdivision_for_zoning(
        area_m2=area_for_filters,
        min_width_m=metrics.get("min_width_m"),
        max_length_m=metrics.get("max_length_m"),
        zoning=zoning,
    )
    report["flip"] = flip_account(
        purchase_pln=None,
        subdivision=report["subdivision"],
        median_per_m2=valuation.get("median_per_m2"),
        valuation_ready=bool(valuation.get("ready")),
        zoning=zoning,
        building_rcn=zone_rcn.get("building"),
        agricultural_rcn=zone_rcn.get("agricultural"),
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


def _trust_cadastral_area(soil: dict, geom_m2: float | None) -> dict:
    """Zostawia powierzchnię ewidencyjną tylko wtedy, gdy opisuje całą działkę."""
    ewid = soil.get("area_m2")
    if cadastral_area_consistent(ewid, geom_m2):
        return soil
    cleaned = dict(soil)
    cleaned["area_m2_kieg_raw"] = ewid
    cleaned["area_ha_kieg_raw"] = soil.get("area_ha")
    cleaned["area_m2"] = None
    cleaned["area_ha"] = None
    cleaned["area_rejected"] = True
    return cleaned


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


def _zoning(result: dict) -> tuple[dict, dict]:
    if not result["ok"]:
        payload = unavailable_zoning(f"Nie policzono przecięcia z planem: {result['error']}")
        return payload, {
            "id": "zoning",
            "name": "Gminny POG / MPZP — przecięcie",
            "status": "error",
            "detail": result["error"],
        }
    payload = result["value"] or unavailable_zoning("Brak wyniku przecięcia z planem.")
    status = "ok" if payload.get("available") else "empty"
    return payload, {
        "id": "zoning",
        "name": "Gminny POG / MPZP — przecięcie",
        "status": status,
        "detail": payload.get("note") or "",
    }


def _mpzp_from_zoning(mpzp: dict, zoning: dict) -> dict:
    zones = zoning.get("mpzp_zones") or []
    if not zones:
        if zoning.get("available"):
            updated = dict(mpzp)
            updated["note"] = (zoning.get("mpzp_note") or mpzp.get("note") or "")
            if mpzp.get("has_mpzp") is None:
                updated["has_mpzp"] = False
            return updated
        return mpzp
    symbols = [item.get("code") for item in zones if item.get("code")]
    return {
        "has_mpzp": True,
        "symbol": ", ".join(symbols[:4]) if symbols else mpzp.get("symbol"),
        "note": zoning.get("mpzp_note") or mpzp.get("note"),
        "zones": zones,
        "source": "gminny WFS MPZP",
    }


def _plan_from_zoning(plan: dict, zoning: dict) -> dict:
    if not zoning.get("available"):
        return plan
    zones = zoning.get("pog_zones") or []
    if not zones and zoning.get("ouz_m2") in (None, 0):
        updated = dict(plan)
        updated["note"] = zoning.get("pog_note") or plan.get("note")
        return updated
    symbols = [item.get("code") for item in zones if item.get("code")]
    in_ouz = zoning.get("in_ouz")
    return {
        "in_ouz": in_ouz,
        "symbol": ", ".join(symbols[:4]) if symbols else plan.get("symbol"),
        "status": "w_ouz" if in_ouz else "poza_ouz" if in_ouz is False else plan.get("status"),
        "note": zoning.get("pog_note") or plan.get("note"),
        "zones": zones,
        "ouz_m2": zoning.get("ouz_m2"),
        "ouz_pct": zoning.get("ouz_pct"),
        "source": "gminny WFS POG",
    }


def _zone_rcn(http, geom, rcn_result: dict, zoning: dict, teryt: str) -> dict:
    empty = {
        "building": {"ready": False, "n": 0, "median_per_m2": None},
        "agricultural": {"ready": False, "n": 0, "median_per_m2": None},
        "note": "Klasyfikacja RCN według stref wymaga geometrii transakcji i gminnego WFS.",
    }
    if not zoning.get("available") or not rcn_result.get("ok"):
        return empty
    features, error, _meta = _rcn_parts(rcn_result["value"])
    if error and not features:
        empty["note"] = f"Nie sklasyfikowano RCN: {error}"
        return empty
    gmina = gmina_teryt_from_parcel(teryt)
    context = zoning
    if gmina:
        try:
            discovered = discover_gmina_services(gmina, http=http)
            fetched = fetch_zoning_context(http, geom, discovered, radius_m=RCN_RADIUS_M)
            if fetched.get("pog") or fetched.get("mpzp"):
                context = {
                    "available": True,
                    "features": fetched,
                }
        except Exception as exc:
            log.info("Nie pobrano stref do klasyfikacji RCN: %s", exc)
    deals = group_transactions(features, geom, RCN_RADIUS_M)
    building = []
    agricultural = []
    classified = 0
    for deal in deals:
        kind = classify_point_against_zoning(deal.get("geom"), context)
        deal["zone_class"] = kind
        if kind:
            classified += 1
        if kind == "building":
            building.append(deal)
        elif kind == "agricultural":
            agricultural.append(deal)
    from datetime import date

    parcel_area = zoning.get("parcel_area_m2")
    building_val = zone_valuation(
        building,
        area_m2=zoning.get("building_m2"),
        parcel_area_m2=parcel_area,
        today=date.today(),
        months=RCN_MONTHS,
    )
    farm_val = zone_valuation(
        agricultural,
        area_m2=zoning.get("agricultural_m2"),
        parcel_area_m2=parcel_area,
        today=date.today(),
        months=RCN_MONTHS,
    )
    payload = {
        "building": _zone_public(building_val),
        "agricultural": _zone_public(farm_val),
        "classified": classified,
        "zone_by_transaction": {
            deal["transaction_id"]: deal.get("zone_class")
            for deal in deals
            if deal.get("transaction_id") and deal.get("zone_class")
        },
        "note": (
            f"Sklasyfikowano {classified} transakcji RCN względem stref POG/MPZP. "
            "Mediana strefy jest gotowa dopiero przy co najmniej 5 porównywalnych sprzedażach "
            "po odfiltrowaniu gruntów zabudowanych i zurbanizowanych."
        ),
    }
    estimate = zone_weighted_estimate(zoning, payload)
    if estimate:
        payload["estimate"] = estimate
    return payload


def _spaced_int(value) -> str:
    digits = str(int(value))
    groups = []
    while digits:
        groups.append(digits[-3:])
        digits = digits[:-3]
    return " ".join(reversed(groups))


def _attach_zone_class(valuation: dict, zone_rcn: dict) -> None:
    mapping = zone_rcn.get("zone_by_transaction") or {}
    for deal in valuation.get("deals") or []:
        kind = mapping.get(deal.get("transaction_id"))
        if kind:
            deal["zone_class"] = kind


def _zone_public(summary: dict) -> dict:
    ready = bool(summary.get("ready"))
    return {
        "ready": ready,
        "n": summary.get("n") or 0,
        "median_per_m2": summary.get("median_per_m2") if ready else None,
        "p25_per_m2": summary.get("p25_per_m2") if ready else None,
        "p75_per_m2": summary.get("p75_per_m2") if ready else None,
        "p40_per_m2": summary.get("p40_per_m2") if ready else None,
        "p60_per_m2": summary.get("p60_per_m2") if ready else None,
        "value_p40": summary.get("value_p40") if ready else None,
        "value_p60": summary.get("value_p60") if ready else None,
        "fallback": summary.get("fallback"),
        "empty_note": summary.get("empty_note"),
        "comps": summary.get("comps") or [],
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


def _gesut_power_note(gesut: dict) -> str:
    power = (gesut.get("networks") or {}).get("power") or {}
    status = power.get("status")
    if status == "crosses":
        return "Według GESUT przewód elektroenergetyczny przecina działkę albo leży na niej. Źródło: KIUT."
    if status == "boundary":
        return "Według GESUT przewód elektroenergetyczny biegnie wzdłuż granicy działki, w odległości do 5 m. Źródło: KIUT."
    if status == "nearby":
        dist = power.get("distance_m")
        return f"Według GESUT najbliższy przewód elektroenergetyczny jest około {dist} m od działki. Źródło: KIUT."
    if status == "none":
        return "Na warstwie GESUT w promieniu 100 m nie widać przewodu elektroenergetycznego. Źródło: KIUT."
    return "Warstwa elektroenergetyczna GESUT nie dała wyniku. Źródło: KIUT."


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
            f"W pobliżu, w oknie około {_spaced_int(radius_m)} m od środka, nie przebiegają linie wysokiego, średniego ani niskiego napięcia ani kable energetyczne. "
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
    features, error, meta = _rcn_parts(result["value"])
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
    valuation["rcn_records"] = meta.get("records", len(features))
    valuation["rcn_pages"] = meta.get("pages")
    valuation["rcn_matched"] = meta.get("matched")
    valuation["rcn_capped"] = bool(meta.get("capped"))
    valuation["grouped_deals"] = len(deals)
    detail = (
        f"Pobrano {len(features)} rekordów działek z rejestru, po złożeniu transakcji "
        f"w promieniu {int(RCN_RADIUS_M)} m zostało {len(deals)}."
    )
    if meta.get("capped"):
        matched = meta.get("matched")
        detail += (
            f" Próbka została ograniczona"
            + (f" (usługa zgłosiła {matched} obiektów)" if matched else "")
            + "."
        )
    return valuation, {"id": "rcn", "name": "RCN — ceny transakcyjne", "status": "ok", "detail": detail}


def _rcn_parts(value) -> tuple[list, str | None, dict]:
    if not value:
        return [], None, {}
    if len(value) == 3:
        features, error, meta = value
        return features or [], error, meta or {}
    features, error = value
    return features or [], error, {"records": len(features or []), "capped": len(features or []) >= 500}
