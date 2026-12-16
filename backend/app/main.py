"""API i strona radaru gruntów."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.analyze import AnalysisError, lookup, summary_from_report
from app.config import STATIC_DIR
from app.db import get_parcel, init_db, list_parcels, upsert_parcel
from app.tenders import tender_status

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)

app = FastAPI(title="Radar gruntów", version="0.1.0")


class AnalyzeIn(BaseModel):
    query: str | None = None
    lon: float | None = Field(default=None, ge=14, le=25)
    lat: float | None = Field(default=None, ge=48, le=56)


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


@app.get("/api/tenders")
def tenders():
    return tender_status()


@app.get("/")
def index():
    page = Path(STATIC_DIR) / "index.html"
    return FileResponse(page)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
