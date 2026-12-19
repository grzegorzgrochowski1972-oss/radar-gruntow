"""API i strona radaru gruntów."""

from __future__ import annotations

import logging
import math
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.analyze import AnalysisError, lookup, summary_from_report
from app.eziudp import gmina_teryt_from_parcel
from app.flip import flip_account, verdict_for_price
from app.services import client, fetch_parcel
from app.wms_proxy import map_layers_for_gmina, render_tile
from app.config import STATIC_DIR
from app.db import (
    create_link_code,
    get_parcel,
    get_subscriber_by_token_hash,
    init_db,
    latest_asking_input,
    list_parcels,
    save_asking_price,
    upsert_parcel,
    upsert_subscriber,
)
from app.identity import hash_secret, new_access_token
from app.notify import notify_saved_asking_price
from app.telegram import (
    bot_username,
    deep_link,
    link_expiry,
    link_instruction,
    new_link_code,
    start_polling,
    telegram_configured,
)
from app.tenders import tender_status
from app.trial import trial_status, trial_window
from app.valuation import OPPORTUNITY_DISCOUNT_PCT, asking_context, compare_asking_price

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)

app = FastAPI(title="Radar gruntów", version="0.1.0")


class AnalyzeIn(BaseModel):
    query: str | None = None
    lon: float | None = Field(default=None, ge=14, le=25)
    lat: float | None = Field(default=None, ge=48, le=56)


class AskingPriceIn(BaseModel):
    teryt: str = Field(min_length=1, max_length=80)
    asking_price_pln: float = Field(gt=0, le=1_000_000_000_000)
    threshold_pct: float = Field(default=OPPORTUNITY_DISCOUNT_PCT, ge=0, le=100)
    extra_costs_pln: float = Field(default=0, ge=0, le=1_000_000_000_000)
    building_rate_per_m2: float | None = Field(default=None, gt=0, le=100_000)
    agricultural_rate_per_m2: float | None = Field(default=None, gt=0, le=100_000)


class FlipPreviewIn(BaseModel):
    teryt: str = Field(min_length=1, max_length=80)
    asking_price_pln: float | None = Field(default=None, gt=0, le=1_000_000_000_000)
    extra_costs_pln: float = Field(default=0, ge=0, le=1_000_000_000_000)
    building_rate_per_m2: float | None = Field(default=None, gt=0, le=100_000)
    agricultural_rate_per_m2: float | None = Field(default=None, gt=0, le=100_000)


class SubscriberIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    discount_threshold_pct: float = Field(default=OPPORTUNITY_DISCOUNT_PCT, ge=0, le=100)
    area: str | None = Field(default=None, max_length=200)
    filters: dict[str, Any] | None = None


@app.on_event("startup")
def startup() -> None:
    try:
        init_db()
    except Exception as exc:
        log.warning("Baza nie jest jeszcze gotowa: %s", exc)
    try:
        start_polling()
    except Exception as exc:
        log.warning("Odpytywanie Telegrama nie wystartowało: %s", exc)


@app.get("/api/health")
def health():
    try:
        init_db()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    return {"ok": True}


@app.post("/api/analyze")
def analyze(body: AnalyzeIn):
    if not body.query and body.lon is None:
        raise HTTPException(status_code=400, detail="Podaj TERYT, obręb i numer albo współrzędne.")
    try:
        result = lookup(query=body.query, lon=body.lon, lat=body.lat)
    except AnalysisError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    if "candidates" in result:
        return result
    wkt = result.pop("wkt")
    summary = summary_from_report(result)
    try:
        upsert_parcel(summary, result, wkt)
    except Exception as exc:
        log.exception("Zapis działki nie powiódł się")
        raise HTTPException(status_code=503, detail=f"Analiza się udała, ale zapis do bazy nie: {exc}") from exc
    return result


@app.get("/api/parcels")
def parcels(
    min_area: float | None = None,
    max_area: float | None = None,
    max_price_m2: float | None = None,
    only_no_mpzp: bool = False,
    exclude_soil_1_3: bool = False,
    require_road: bool = False,
    min_neighbors: int | None = Query(default=None, ge=0),
):
    try:
        rows = list_parcels(
            {
                "min_area": min_area,
                "max_area": max_area,
                "max_price_m2": max_price_m2,
                "only_no_mpzp": only_no_mpzp,
                "exclude_soil_1_3": exclude_soil_1_3,
                "require_road": require_road,
                "min_neighbors": min_neighbors,
            }
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    return {"items": rows}


@app.get("/api/parcel")
def parcel(teryt: str):
    try:
        report = get_parcel(teryt)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    if report is None:
        raise HTTPException(status_code=404, detail="Tej działki nie ma jeszcze w bazie prześwietleń.")
    return report


@app.post("/api/asking-price")
def post_asking_price(body: AskingPriceIn):
    teryt = _clean_teryt(body.teryt)
    report = _load_report(teryt)
    comparison = _comparison_for(report, body.asking_price_pln, body.threshold_pct, body.extra_costs_pln)
    if comparison["asking_price_pln"] <= 0:
        raise HTTPException(status_code=400, detail="Podaj cenę ofertową większą od zera.")
    try:
        saved = save_asking_price(teryt, comparison)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    view = dict(saved)
    view["building_rate_per_m2"] = body.building_rate_per_m2
    view["agricultural_rate_per_m2"] = body.agricultural_rate_per_m2
    saved.update(_deal_view(report, view))
    try:
        notify_saved_asking_price(teryt, saved, report)
    except Exception:
        log.warning("Powiadomienie o okazji nie zostało wysłane dla działki %s.", teryt)
    return saved


@app.get("/api/asking-price")
def get_asking_price(teryt: str):
    cleaned = _clean_teryt(teryt)
    report = _load_report(cleaned)
    try:
        stored = latest_asking_input(cleaned)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    if stored is None:
        return {"item": None}
    comparison = _comparison_for(
        report,
        stored["asking_price_pln"],
        stored["threshold_pct"],
        stored.get("extra_costs_pln") or 0,
    )
    comparison["building_rate_per_m2"] = None
    comparison["agricultural_rate_per_m2"] = None
    item = {
        **comparison,
        "teryt": cleaned,
        "id": stored["id"],
        "created_at": stored["created_at"],
        "saved": True,
    }
    item.update(_deal_view(report, item))
    return {"item": item}


@app.post("/api/subscribers")
def post_subscriber(body: SubscriberIn):
    email = _clean_email(body.email)
    area = (body.area or "").strip() or None
    filters = _clean_filters(body.filters)
    raw_token, token_hash = new_access_token()
    started_at, ends_at = trial_window()
    try:
        saved = upsert_subscriber(
            email,
            body.discount_threshold_pct,
            area,
            filters,
            token_hash,
            started_at,
            ends_at,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    trial = trial_status(saved["trial_started_at"], saved["trial_ends_at"])
    threshold = _format_threshold(saved["discount_threshold_pct"])
    if saved["inserted"]:
        message = (
            f"Adres został zapisany. Uruchomiono 7-dniowy okres próbny. {trial['message']} "
            f"Próg rabatu to {threshold}%."
        )
    else:
        message = (
            f"Ten adres był już zapisany. Zaktualizowano próg rabatu do {threshold}%. {trial['message']}"
        )
    return {
        "ok": True,
        "saved": True,
        "updated": not saved["inserted"],
        "discount_threshold_pct": saved["discount_threshold_pct"],
        "area": saved["area"],
        "message": message,
        "access_token": raw_token,
        "trial": trial,
        "telegram": _telegram_view(saved),
    }


@app.get("/api/subscription")
def subscription(authorization: str | None = Header(default=None)):
    saved = _subscriber_from_authorization(authorization)
    return _subscription_payload(saved)


@app.get("/api/telegram")
def telegram_public_status():
    if telegram_configured():
        return {"configured": True}
    return {
        "configured": False,
        "message": "Telegram nie jest jeszcze podłączony.",
    }


@app.post("/api/telegram/link")
def telegram_link(authorization: str | None = Header(default=None)):
    saved = _subscriber_from_authorization(authorization)
    if not telegram_configured():
        return {
            "configured": False,
            "linked": saved["telegram_chat_id"] is not None,
            "message": "Telegram nie jest jeszcze podłączony.",
        }
    code = new_link_code()
    try:
        create_link_code(saved["id"], hash_secret(code), link_expiry())
        username = bot_username()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Nie udało się przygotować kodu: {exc}") from exc
    link = deep_link(username, code)
    return {
        "configured": True,
        "linked": saved["telegram_chat_id"] is not None,
        "code": code,
        "deep_link": link,
        "expires_in_minutes": 30,
        "instruction": link_instruction(link is not None),
    }


@app.get("/api/tenders")
def tenders():
    return tender_status()


def _load_report(teryt: str) -> dict:
    try:
        report = get_parcel(teryt)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    if report is None:
        raise HTTPException(
            status_code=404,
            detail="Tej działki nie ma jeszcze w bazie. Najpierw ją prześwietl.",
        )
    return report


def _comparison_for(
    report: dict,
    asking_price_pln: float,
    threshold_pct: float,
    extra_costs_pln: float = 0,
) -> dict:
    context = asking_context(report)
    comparison = compare_asking_price(
        asking_price_pln,
        area_m2=context["area_m2"],
        median_per_m2=context["median_per_m2"],
        valuation_ready=context["valuation_ready"],
        threshold_pct=threshold_pct,
    )
    comparison["extra_costs_pln"] = float(extra_costs_pln or 0)
    return comparison


def _deal_view(report: dict, comparison: dict) -> dict:
    valuation = report.get("valuation") or {}
    zone_rcn = report.get("zone_rcn") or {}
    building_override = comparison.get("building_rate_per_m2")
    farm_override = comparison.get("agricultural_rate_per_m2")
    return {
        "flip": flip_account(
            purchase_pln=comparison.get("asking_price_pln"),
            subdivision=report.get("subdivision") or {},
            median_per_m2=valuation.get("median_per_m2") if valuation.get("ready") else None,
            valuation_ready=bool(valuation.get("ready")),
            costs_pln=comparison.get("extra_costs_pln") or 0,
            zoning=report.get("zoning") or {},
            building_rate_per_m2=building_override,
            agricultural_rate_per_m2=farm_override,
            building_rate_source="user" if building_override else None,
            agricultural_rate_source="user" if farm_override else None,
            building_rcn=zone_rcn.get("building"),
            agricultural_rcn=zone_rcn.get("agricultural"),
        ),
        "verdict": verdict_for_price(report, comparison),
    }


@app.get("/api/map/layers")
def map_layers(
    lon: float | None = Query(default=None, ge=14, le=25),
    lat: float | None = Query(default=None, ge=48, le=56),
    gmina: str | None = None,
    teryt: str | None = None,
):
    code = None
    if gmina:
        digits = "".join(ch for ch in gmina if ch.isdigit())
        code = digits[:6] if len(digits) >= 6 else None
    if not code and teryt:
        code = gmina_teryt_from_parcel(teryt)
    parcel_teryt = teryt
    if not code and lon is not None and lat is not None:
        try:
            with client() as http:
                found = fetch_parcel(http, query=None, lon=lon, lat=lat)
            parcel = found.get("parcel") or {}
            parcel_teryt = parcel.get("teryt")
            code = gmina_teryt_from_parcel(parcel_teryt)
        except Exception as exc:
            log.info("Nie ustalono gminy dla warstw mapy: %s", exc)
    payload = map_layers_for_gmina(code)
    payload["parcel_teryt"] = parcel_teryt
    payload["lon"] = lon
    payload["lat"] = lat
    return payload


@app.get("/api/map/tiles/{layer_id}/{z}/{x}/{y}.png")
def map_tile(layer_id: str, z: int, x: int, y: int, gmina: str | None = None):
    code = None
    if gmina:
        digits = "".join(ch for ch in gmina if ch.isdigit())
        code = digits[:6] if len(digits) >= 6 else None
    try:
        png = render_tile(layer_id, z, x, y, code)
    except KeyError:
        raise HTTPException(status_code=404, detail="Nie znam takiej warstwy mapy.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=300"})


@app.post("/api/flip-preview")
def flip_preview(body: FlipPreviewIn):
    teryt = _clean_teryt(body.teryt)
    report = _load_report(teryt)
    comparison = {
        "asking_price_pln": body.asking_price_pln,
        "extra_costs_pln": body.extra_costs_pln or 0,
        "building_rate_per_m2": body.building_rate_per_m2,
        "agricultural_rate_per_m2": body.agricultural_rate_per_m2,
        "comparable": False,
    }
    if body.asking_price_pln:
        comparison = _comparison_for(report, body.asking_price_pln, OPPORTUNITY_DISCOUNT_PCT, body.extra_costs_pln or 0)
        comparison["building_rate_per_m2"] = body.building_rate_per_m2
        comparison["agricultural_rate_per_m2"] = body.agricultural_rate_per_m2
    deal = _deal_view(report, comparison)
    return {"flip": deal["flip"], "verdict": deal["verdict"]}


def _clean_teryt(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) < 3 or len(cleaned) > 80:
        raise HTTPException(status_code=400, detail="Podaj identyfikator TERYT działki.")
    return cleaned


def _clean_email(value: str) -> str:
    email = value.strip().lower()
    if len(email) > 254 or not _EMAIL.match(email):
        raise HTTPException(status_code=400, detail="Podaj prawidłowy adres e-mail.")
    return email


def _clean_filters(raw: dict | None) -> dict | None:
    if not raw:
        return None
    cleaned: dict[str, Any] = {}
    for key in ("min_area", "max_area", "max_price_m2"):
        number = _optional_float(raw.get(key))
        if number is not None and number >= 0:
            cleaned[key] = number
    neighbors = _optional_float(raw.get("min_neighbors"))
    if neighbors is not None and neighbors >= 0:
        cleaned["min_neighbors"] = int(neighbors)
    for key in ("only_no_mpzp", "exclude_soil_1_3", "require_road"):
        if key not in raw or raw[key] in (None, ""):
            continue
        value = raw[key]
        if isinstance(value, str):
            cleaned[key] = value.strip().lower() in {"1", "true", "tak", "yes", "on"}
        else:
            cleaned[key] = bool(value)
    return cleaned or None


def _optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _subscriber_from_authorization(authorization: str | None) -> dict:
    token = _bearer(authorization)
    try:
        saved = get_subscriber_by_token_hash(hash_secret(token))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    if saved is None:
        raise HTTPException(status_code=401, detail="Nie rozpoznaję tego zapisu. Zapisz adres jeszcze raz.")
    return saved


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.strip():
        raise HTTPException(status_code=401, detail="Najpierw zapisz adres e-mail. To uruchamia okres próbny.")
    scheme, _, value = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise HTTPException(status_code=401, detail="Nie rozpoznaję tego zapisu. Zapisz adres jeszcze raz.")
    return value.strip()


def _subscription_payload(saved: dict) -> dict:
    return {
        "discount_threshold_pct": saved["discount_threshold_pct"],
        "area": saved["area"],
        "trial": trial_status(saved["trial_started_at"], saved["trial_ends_at"]),
        "telegram": _telegram_view(saved),
    }


def _telegram_view(saved: dict) -> dict:
    configured = telegram_configured()
    linked = saved.get("telegram_chat_id") is not None
    view = {"configured": configured, "linked": linked}
    if not configured:
        view["message"] = "Telegram nie jest jeszcze podłączony."
    elif linked:
        view["message"] = "Telegram jest powiązany z tym zapisem."
    else:
        view["message"] = "Telegram jest dostępny. Wygeneruj kod i naciśnij Start w bocie."
    return view


def _format_threshold(value: float | None) -> str:
    number = 0 if value is None else float(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.2f}".rstrip("0").rstrip(".").replace(".", ",")


@app.get("/")
def index():
    page = Path(STATIC_DIR) / "index.html"
    return FileResponse(page)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
