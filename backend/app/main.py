"""API i strona radaru gruntów."""

from __future__ import annotations

import logging
import math
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.analyze import AnalysisError, lookup, summary_from_report
from app.config import STATIC_DIR
from app.db import (
    get_parcel,
    init_db,
    latest_asking_input,
    list_parcels,
    save_asking_price,
    upsert_parcel,
    upsert_subscriber,
)
from app.tenders import tender_status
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
    comparison = _comparison_for(report, body.asking_price_pln, body.threshold_pct)
    if comparison["asking_price_pln"] <= 0:
        raise HTTPException(status_code=400, detail="Podaj cenę ofertową większą od zera.")
    try:
        return save_asking_price(teryt, comparison)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc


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
    comparison = _comparison_for(report, stored["asking_price_pln"], stored["threshold_pct"])
    return {
        "item": {
            **comparison,
            "teryt": cleaned,
            "id": stored["id"],
            "created_at": stored["created_at"],
            "saved": True,
        }
    }


@app.post("/api/subscribers")
def post_subscriber(body: SubscriberIn):
    email = _clean_email(body.email)
    area = (body.area or "").strip() or None
    filters = _clean_filters(body.filters)
    try:
        saved = upsert_subscriber(email, body.discount_threshold_pct, area, filters)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    threshold = _format_threshold(saved["discount_threshold_pct"])
    if saved["inserted"]:
        message = f"Adres został zapisany. Próg rabatu to {threshold}%."
    else:
        message = f"Ten adres był już zapisany. Zaktualizowano próg rabatu do {threshold}%."
    return {
        "ok": True,
        "saved": True,
        "updated": not saved["inserted"],
        "discount_threshold_pct": saved["discount_threshold_pct"],
        "area": saved["area"],
        "message": message,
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


def _comparison_for(report: dict, asking_price_pln: float, threshold_pct: float) -> dict:
    context = asking_context(report)
    return compare_asking_price(
        asking_price_pln,
        area_m2=context["area_m2"],
        median_per_m2=context["median_per_m2"],
        valuation_ready=context["valuation_ready"],
        threshold_pct=threshold_pct,
    )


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
