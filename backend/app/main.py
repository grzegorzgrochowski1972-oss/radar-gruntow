"""API i strona radaru gruntów."""

from __future__ import annotations

import logging
import math
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.analyze import AnalysisError, lookup, summary_from_report
from app.eziudp import gmina_teryt_from_parcel
from app.flip import flip_account, verdict_for_price
from app.services import client, fetch_parcel
from app.wms_proxy import map_layers_for_gmina, render_tile
from app.config import STATIC_DIR
from app.seo import (
    ROBOTS_TXT,
    SITEMAP_XML,
    canonical_redirect_url,
    request_host,
    should_redirect_to_canonical,
)
from app.db import (
    activate_subscriber_plan,
    create_link_code,
    delete_private_listing,
    get_parcel,
    get_private_listing,
    get_subscriber_by_token_hash,
    init_db,
    latest_asking_input,
    list_parcels,
    list_private_listings,
    parcels_with_rcn_for_location,
    save_asking_price,
    save_private_listing,
    upsert_parcel,
    upsert_subscriber,
)
from app.listings import (
    ListingFetchError,
    ListingUrlError,
    apply_overrides,
    classify_seller,
    compare_listing_to_rcn,
    fetch_listing_page,
    parse_listings,
    seller_badge,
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
from app.plans import (
    PAYMENTS_NOTE,
    PlanError,
    assert_can_activate,
    catalog_payload,
    paid_window,
    plan_status,
)
from app.tenders import tender_status
from app.trial import trial_status, trial_window
from app.valuation import OPPORTUNITY_DISCOUNT_PCT, asking_context, compare_asking_price

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)

app = FastAPI(title="Ar — Radar gruntów", version="0.1.0")


@app.middleware("http")
async def canonical_host_redirect(request: Request, call_next):
    host = request_host(request.headers)
    if should_redirect_to_canonical(host, request.url.path):
        target = canonical_redirect_url(request.url.path, request.url.query)
        return RedirectResponse(url=target, status_code=301)
    return await call_next(request)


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


class TestPlanIn(BaseModel):
    plan: str = Field(min_length=3, max_length=40)


class ListingEvaluateIn(BaseModel):
    url: str | None = Field(default=None, max_length=2000)
    text: str | None = Field(default=None, max_length=50_000)
    title: str | None = Field(default=None, max_length=300)
    teryt: str | None = Field(default=None, max_length=80)
    price_pln: float | None = Field(default=None, gt=0, le=1_000_000_000_000)
    area_m2: float | None = Field(default=None, gt=0, le=100_000_000)
    location_text: str | None = Field(default=None, max_length=300)


class ListingSaveIn(BaseModel):
    source_url: str | None = Field(default=None, max_length=2000)
    title: str | None = Field(default=None, max_length=300)
    location_text: str | None = Field(default=None, max_length=300)
    teryt: str | None = Field(default=None, max_length=80)
    price_pln: float | None = Field(default=None, gt=0, le=1_000_000_000_000)
    area_m2: float | None = Field(default=None, gt=0, le=100_000_000)
    seller_type: str | None = Field(default=None, max_length=40)
    seller_signals: str | list[str] | None = None
    raw_excerpt: str | None = Field(default=None, max_length=2000)
    gmina: str | None = Field(default=None, max_length=120)
    powiat: str | None = Field(default=None, max_length=120)


class ListingInboundIn(BaseModel):
    subject: str | None = Field(default=None, max_length=500)
    text: str | None = Field(default=None, max_length=80_000)
    url: str | None = Field(default=None, max_length=2000)
    source: str | None = Field(default=None, max_length=120)


class ListingApplyIn(BaseModel):
    teryt: str = Field(min_length=3, max_length=80)
    asking_price_pln: float = Field(gt=0, le=1_000_000_000_000)
    listing_id: int | None = Field(default=None, ge=1)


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
    plan = plan_status(saved)
    threshold = _format_threshold(saved["discount_threshold_pct"])
    if saved["inserted"]:
        message = (
            f"Adres został zapisany. Uruchomiono 7-dniowy okres próbny. {trial['message']} "
            f"Próg rabatu to {threshold}%. Po trialu pierwszy miesiąc kosztuje 199 zł, potem 299 zł/mies."
        )
    else:
        message = (
            f"Ten adres był już zapisany. Zaktualizowano próg rabatu do {threshold}%. {plan['message']}"
        )
    payload = _subscription_payload(saved)
    payload.update(
        {
            "ok": True,
            "saved": True,
            "updated": not saved["inserted"],
            "message": message,
            "access_token": raw_token,
        }
    )
    return payload


@app.get("/api/plans")
def plans_catalog():
    return catalog_payload()


@app.get("/api/subscription")
def subscription(authorization: str | None = Header(default=None)):
    saved = _subscriber_from_authorization(authorization)
    return _subscription_payload(saved)


@app.post("/api/subscription/test-plan")
def subscription_test_plan(body: TestPlanIn, authorization: str | None = Header(default=None)):
    saved = _subscriber_from_authorization(authorization)
    try:
        target = assert_can_activate(saved, body.plan)
    except PlanError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    started_at, ends_at = paid_window()
    promo_used = True
    try:
        updated = activate_subscriber_plan(
            saved["id"],
            target,
            started_at,
            ends_at,
            promo_used=promo_used,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    payload = _subscription_payload(updated)
    payload["ok"] = True
    payload["test_mode"] = True
    payload["message"] = (
        f"W trybie testowym aktywowano: {payload['plan']['plan_name']}. {PAYMENTS_NOTE}"
    )
    return payload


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


@app.post("/api/listings/evaluate")
def evaluate_listing(body: ListingEvaluateIn):
    items, fetch_note = _listings_from_input(body.url, body.text, body.title)
    if not items:
        raise HTTPException(
            status_code=400,
            detail="Nie znaleziono treści ogłoszenia. Wklej link albo tekst oferty lub alertu.",
        )
    overrides = {
        "title": body.title,
        "teryt": body.teryt,
        "price_pln": body.price_pln,
        "area_m2": body.area_m2,
        "location_text": body.location_text,
    }
    evaluated = [_evaluate_parsed_listing(apply_overrides(item, overrides if len(items) == 1 else {})) for item in items]
    return {
        "items": evaluated,
        "item": evaluated[0],
        "fetch_note": fetch_note,
        "message": fetch_note,
    }


@app.post("/api/listings")
def save_listing(body: ListingSaveIn):
    parsed = {
        "source_url": (body.source_url or "").strip() or None,
        "title": (body.title or "").strip() or None,
        "location_text": (body.location_text or "").strip() or None,
        "teryt": (body.teryt or "").strip() or None,
        "price_pln": body.price_pln,
        "area_m2": body.area_m2,
        "seller_type": body.seller_type,
        "seller_signals": body.seller_signals,
        "raw_excerpt": body.raw_excerpt,
        "gmina": body.gmina,
        "powiat": body.powiat,
    }
    if not any((parsed["title"], parsed["price_pln"], parsed["area_m2"], parsed["source_url"], parsed["raw_excerpt"])):
        raise HTTPException(status_code=400, detail="Brak danych ogłoszenia do zapisania.")
    evaluated = _evaluate_parsed_listing(parsed)
    try:
        saved = save_private_listing(evaluated)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    return saved


@app.get("/api/listings")
def listings(
    only_private: bool = Query(default=True),
    only_opportunities: bool = Query(default=False),
):
    try:
        rows = list_private_listings(only_private=only_private, only_opportunities=only_opportunities)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    for row in rows:
        row["seller_badge"] = seller_badge(row.get("seller_type"))
    return {"items": rows}


@app.delete("/api/listings/{listing_id}")
def remove_listing(listing_id: int):
    try:
        deleted = delete_private_listing(listing_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Tego ogłoszenia nie ma na liście.")
    return {"ok": True, "deleted": True, "id": listing_id}


@app.post("/api/listings/inbound")
def inbound_listing(body: ListingInboundIn):
    subject = (body.subject or "").strip()
    text = (body.text or "").strip()
    url = (body.url or "").strip() or None
    source = (body.source or "").strip() or None
    if not subject and not text and not url:
        raise HTTPException(
            status_code=400,
            detail="Podaj temat, treść albo adres z alertu.",
        )
    combined = "\n".join(part for part in (subject, text, url or "") if part)
    items, fetch_note = _listings_from_input(url if not text else None, combined, subject or None)
    if not items:
        raise HTTPException(
            status_code=400,
            detail=fetch_note
            or "Nie udało się odczytać ogłoszenia z alertu. Wklej treść wiadomości.",
        )
    saved_items = []
    try:
        for item in items:
            if source and not item.get("source_url"):
                item["raw_excerpt"] = ((item.get("raw_excerpt") or "") + f" [{source}]").strip()
            evaluated = _evaluate_parsed_listing(item)
            saved_items.append(save_private_listing(evaluated))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    return {
        "ok": True,
        "saved": len(saved_items),
        "items": saved_items,
        "fetch_note": fetch_note,
        "message": f"Zapisano {len(saved_items)} {_listing_word(len(saved_items))} z alertu.",
    }


@app.post("/api/listings/apply-parcel")
def apply_listing_parcel(body: ListingApplyIn):
    teryt = _clean_teryt(body.teryt)
    report = None
    try:
        report = get_parcel(teryt)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    if report is None:
        try:
            result = lookup(query=teryt)
        except AnalysisError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        if "candidates" in result:
            return result
        wkt = result.pop("wkt")
        summary = summary_from_report(result)
        try:
            upsert_parcel(summary, result, wkt)
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Analiza się udała, ale zapis do bazy nie: {exc}",
            ) from exc
        report = result
    comparison = _comparison_for(report, body.asking_price_pln, OPPORTUNITY_DISCOUNT_PCT, 0)
    if comparison["asking_price_pln"] <= 0:
        raise HTTPException(status_code=400, detail="Podaj cenę ofertową większą od zera.")
    try:
        saved = save_asking_price(teryt, comparison)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    view = dict(saved)
    view["building_rate_per_m2"] = None
    view["agricultural_rate_per_m2"] = None
    saved.update(_deal_view(report, view))
    try:
        notify_saved_asking_price(teryt, saved, report)
    except Exception:
        log.warning("Powiadomienie o okazji nie zostało wysłane dla działki %s.", teryt)
    if body.listing_id:
        try:
            listing = get_private_listing(body.listing_id)
        except Exception:
            listing = None
        saved["listing_id"] = body.listing_id if listing else None
    saved["report"] = report
    return saved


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
        raise HTTPException(status_code=404, detail="Nie rozpoznano takiej warstwy mapy.")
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


def _listings_from_input(
    url: str | None,
    text: str | None,
    title: str | None,
) -> tuple[list[dict], str | None]:
    pasted = (text or "").strip()
    link = (url or "").strip() or None
    fetch_note = None
    fetched = None
    if pasted:
        items = parse_listings(pasted, source_url=link, title=title)
        return items, fetch_note
    if link:
        try:
            fetched = fetch_listing_page(link)
        except ListingUrlError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ListingFetchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        items = [fetched]
        if title and not fetched.get("title"):
            fetched["title"] = title
        return items, fetch_note
    return [], fetch_note


def _evaluate_parsed_listing(parsed: dict) -> dict:
    item = dict(parsed)
    if item.get("price_pln") is not None and item.get("area_m2"):
        item["price_per_m2"] = round(float(item["price_pln"]) / float(item["area_m2"]), 2)
    parcel_report = None
    teryt = (item.get("teryt") or "").strip() or None
    if teryt:
        try:
            parcel_report = get_parcel(teryt)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    location_rows = []
    if not teryt:
        try:
            location_rows = parcels_with_rcn_for_location(
                gmina=item.get("gmina"),
                powiat=item.get("powiat"),
                location_text=item.get("location_text"),
            )
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Baza niedostępna: {exc}") from exc
    comparison = compare_listing_to_rcn(
        item,
        parcel_report=parcel_report,
        location_rows=location_rows,
    )
    item.update(comparison)
    if not item.get("seller_type"):
        item.update(classify_seller(item.get("raw_excerpt") or item.get("title") or ""))
    item["seller_badge"] = seller_badge(item.get("seller_type"))
    item["parcel_in_db"] = bool(parcel_report) if teryt else False
    return item


def _listing_word(count: int) -> str:
    if count == 1:
        return "ogłoszenie"
    if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        return "ogłoszenia"
    return "ogłoszeń"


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
        raise HTTPException(status_code=401, detail="Ten zapis nie został rozpoznany. Zapisz adres jeszcze raz.")
    return saved


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.strip():
        raise HTTPException(status_code=401, detail="Najpierw zapisz adres e-mail. To uruchamia okres próbny.")
    scheme, _, value = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise HTTPException(status_code=401, detail="Ten zapis nie został rozpoznany. Zapisz adres jeszcze raz.")
    return value.strip()


def _subscription_payload(saved: dict) -> dict:
    plan = plan_status(saved)
    return {
        "discount_threshold_pct": saved["discount_threshold_pct"],
        "area": saved["area"],
        "trial": trial_status(saved["trial_started_at"], saved["trial_ends_at"]),
        "plan": plan,
        "payments": {
            "mode": "test",
            "note": PAYMENTS_NOTE,
        },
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


@app.get("/robots.txt")
def robots_txt():
    return PlainTextResponse(ROBOTS_TXT, media_type="text/plain")


@app.get("/sitemap.xml")
def sitemap_xml():
    return Response(content=SITEMAP_XML, media_type="application/xml")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
