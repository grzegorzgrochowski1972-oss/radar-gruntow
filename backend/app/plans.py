"""Cennik abonamentu: Darmowy, Start, Inwestor, Pro oraz raport PDF.

Ceny są brutto w PLN. Płatności są jednorazowe za okres (bez tokenów karty).
Uprawnienia liczy funkcja entitlements(). Trial 7 dni daje funkcje Inwestora.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from app.trial import TRIAL_DAYS, aware, days_left_phrase, pl_date, trial_status, trial_window

PLAN_TRIAL = "trial"
PLAN_FREE = "free"
PLAN_START = "start"
PLAN_INWESTOR = "inwestor"
PLAN_PRO = "pro"
PLAN_COMP = "comp"

# Legacy codes from the previous 199/299 model.
PLAN_PROMO = "promo"
PLAN_REGULAR = "regular"

PERIOD_MONTH_DAYS = 30
PERIOD_YEAR_DAYS = 365
PAID_PERIOD_DAYS = PERIOD_MONTH_DAYS

FREE_ANALYSES_PER_MONTH = 5
START_MAX_GMINY = 2
PRO_MAX_USERS = 3

PRICE_START_MONTH = 49
PRICE_START_YEAR = 490
PRICE_INWESTOR_MONTH = 99
PRICE_INWESTOR_YEAR = 990
PRICE_INWESTOR_PROMO = 49
PRICE_PRO_MONTH = 199
PRICE_PRO_YEAR = 1990
PRICE_REPORT_PDF = 39

# Kept so older imports do not break during the transition.
PROMO_PRICE_PLN = PRICE_INWESTOR_PROMO
REGULAR_PRICE_PLN = PRICE_INWESTOR_MONTH

PRODUCT_START_MONTH = "start_month"
PRODUCT_START_YEAR = "start_year"
PRODUCT_INWESTOR_PROMO = "inwestor_promo"
PRODUCT_INWESTOR_MONTH = "inwestor_month"
PRODUCT_INWESTOR_YEAR = "inwestor_year"
PRODUCT_PRO_MONTH = "pro_month"
PRODUCT_PRO_YEAR = "pro_year"
PRODUCT_REPORT_PDF = "report_pdf"

PAYMENTS_MODE = "paynow"
PAYMENTS_NOTE = (
    "Płatności online (BLIK, szybki przelew, karta Visa i Mastercard, Apple Pay, Google Pay) "
    "obsługuje Paynow (mBank). Każdy okres jest opłacany osobno, bez automatycznego pobrania z karty."
)
PAYMENTS_PENDING_NOTE = "Płatności online Paynow są w trakcie aktywacji."

PRODUCTS = {
    PRODUCT_START_MONTH: {
        "code": PRODUCT_START_MONTH,
        "plan_code": PLAN_START,
        "name": "Start — 30 dni",
        "price_pln": PRICE_START_MONTH,
        "period_days": PERIOD_MONTH_DAYS,
        "period_label": "30 dni",
        "kind": "subscription",
    },
    PRODUCT_START_YEAR: {
        "code": PRODUCT_START_YEAR,
        "plan_code": PLAN_START,
        "name": "Start — rok",
        "price_pln": PRICE_START_YEAR,
        "period_days": PERIOD_YEAR_DAYS,
        "period_label": "rok",
        "kind": "subscription",
    },
    PRODUCT_INWESTOR_PROMO: {
        "code": PRODUCT_INWESTOR_PROMO,
        "plan_code": PLAN_INWESTOR,
        "name": "Inwestor — pierwsze 30 dni w promocji",
        "price_pln": PRICE_INWESTOR_PROMO,
        "period_days": PERIOD_MONTH_DAYS,
        "period_label": "30 dni",
        "kind": "subscription",
        "promo": True,
    },
    PRODUCT_INWESTOR_MONTH: {
        "code": PRODUCT_INWESTOR_MONTH,
        "plan_code": PLAN_INWESTOR,
        "name": "Inwestor — 30 dni",
        "price_pln": PRICE_INWESTOR_MONTH,
        "period_days": PERIOD_MONTH_DAYS,
        "period_label": "30 dni",
        "kind": "subscription",
    },
    PRODUCT_INWESTOR_YEAR: {
        "code": PRODUCT_INWESTOR_YEAR,
        "plan_code": PLAN_INWESTOR,
        "name": "Inwestor — rok",
        "price_pln": PRICE_INWESTOR_YEAR,
        "period_days": PERIOD_YEAR_DAYS,
        "period_label": "rok",
        "kind": "subscription",
    },
    PRODUCT_PRO_MONTH: {
        "code": PRODUCT_PRO_MONTH,
        "plan_code": PLAN_PRO,
        "name": "Pro — 30 dni",
        "price_pln": PRICE_PRO_MONTH,
        "period_days": PERIOD_MONTH_DAYS,
        "period_label": "30 dni",
        "kind": "subscription",
    },
    PRODUCT_PRO_YEAR: {
        "code": PRODUCT_PRO_YEAR,
        "plan_code": PLAN_PRO,
        "name": "Pro — rok",
        "price_pln": PRICE_PRO_YEAR,
        "period_days": PERIOD_YEAR_DAYS,
        "period_label": "rok",
        "kind": "subscription",
    },
    PRODUCT_REPORT_PDF: {
        "code": PRODUCT_REPORT_PDF,
        "plan_code": None,
        "name": "Raport PDF działki",
        "price_pln": PRICE_REPORT_PDF,
        "period_days": 0,
        "period_label": "jednorazowo",
        "kind": "report",
    },
}

PLAN_CATALOG = (
    {
        "code": PLAN_FREE,
        "name": "Darmowy",
        "short_name": "Darmowy (0 zł)",
        "price_pln": 0,
        "price_year_pln": 0,
        "period_label": "bezterminowo",
        "price_label": "0 zł",
        "highlight": False,
        "summary": "Do 5 analiz działek w miesiącu kalendarzowym. Lista przetargów bez oznaczeń okazji. Bez alertów.",
        "features": [
            "5 analiz działek w miesiącu kalendarzowym",
            "Lista przetargów bez oznaczeń okazji RCN",
            "Bez alertów e-mail i Telegram",
            "Raport PDF działki za 39 zł",
            "5 pytań AI dziennie, gdy funkcje AI są włączone",
        ],
    },
    {
        "code": PLAN_START,
        "name": "Start",
        "short_name": "Start (49 zł / 30 dni)",
        "price_pln": PRICE_START_MONTH,
        "price_year_pln": PRICE_START_YEAR,
        "period_label": "30 dni",
        "price_label": "49 zł / 30 dni albo 490 zł / rok",
        "highlight": False,
        "summary": "Nielimitowane analizy, porównanie z RCN, okazje w przetargach i alerty w maksymalnie 2 gminach.",
        "features": [
            "Nielimitowane analizy działek i porównanie z RCN",
            "Przetargi z oznaczeniem okazji",
            "Ocena wklejonego ogłoszenia prywatnego",
            "Alerty Telegram i e-mail w maksymalnie 2 gminach",
            "Bez adresu do przekazywania alertów z portali",
            "Raport PDF działki za 39 zł",
            "30 pytań AI dziennie, gdy funkcje AI są włączone",
        ],
    },
    {
        "code": PLAN_INWESTOR,
        "name": "Inwestor",
        "short_name": "Inwestor (99 zł / 30 dni)",
        "price_pln": PRICE_INWESTOR_MONTH,
        "price_year_pln": PRICE_INWESTOR_YEAR,
        "period_label": "30 dni",
        "price_label": "99 zł / 30 dni albo 990 zł / rok",
        "highlight": True,
        "highlight_label": "Najczęściej wybierany",
        "promo_price_pln": PRICE_INWESTOR_PROMO,
        "summary": "Pełne alerty, nielimitowane gminy w regionie, Telegram i adres do przekazywania alertów z portali.",
        "features": [
            "Wszystko z planu Start",
            "Alerty o przetargach, rynku i zmianach planów",
            "Nielimitowane gminy w obserwowanym regionie",
            "Adres do przekazywania alertów e-mail z portali",
            "Promocja na start: pierwsze 30 dni za 49 zł, raz na konto",
            "Raport PDF działki za 39 zł",
            "100 pytań AI dziennie, gdy funkcje AI są włączone",
        ],
    },
    {
        "code": PLAN_PRO,
        "name": "Pro",
        "short_name": "Pro (199 zł / 30 dni)",
        "price_pln": PRICE_PRO_MONTH,
        "price_year_pln": PRICE_PRO_YEAR,
        "period_label": "30 dni",
        "price_label": "199 zł / 30 dni albo 1990 zł / rok",
        "highlight": False,
        "summary": "Wszystko z planu Inwestor, nielimitowane raporty PDF działek i miejsce na zespół do 3 osób.",
        "features": [
            "Wszystko z planu Inwestor",
            "Raporty PDF działek bez limitu",
            "Zespół do 3 użytkowników — zaproszenia wkrótce",
            "300 pytań AI dziennie, gdy funkcje AI są włączone",
        ],
    },
)

_PLAN_BY_CODE = {item["code"]: item for item in PLAN_CATALOG}
_PLAN_BY_CODE[PLAN_TRIAL] = {
    "code": PLAN_TRIAL,
    "name": "Trial 7 dni",
    "short_name": "Trial 7 dni (0 zł)",
    "price_pln": 0,
    "price_year_pln": 0,
    "period_days": TRIAL_DAYS,
    "period_label": "7 dni",
    "price_label": "0 zł / 7 dni",
    "summary": "Przez 7 dni funkcje planu Inwestor, bez opłaty.",
    "features": [
        "Funkcje planu Inwestor przez 7 dni",
        "Alerty Telegram i e-mail",
        "Bez opłaty na start",
    ],
}
_PLAN_BY_CODE[PLAN_COMP] = {
    "code": PLAN_COMP,
    "name": "Dostęp przyznany",
    "short_name": "Dostęp przyznany",
    "price_pln": 0,
    "price_year_pln": 0,
    "period_label": "do daty końcowej",
    "price_label": "0 zł",
    "summary": "Pełny dostęp Pro przyznany administracyjnie do wskazanej daty.",
    "features": ["Pełne funkcje planu Pro do daty końcowej"],
}

PAID_PLANS = frozenset({PLAN_START, PLAN_INWESTOR, PLAN_PRO, PLAN_COMP})
ALERT_PLANS = frozenset({PLAN_TRIAL, PLAN_START, PLAN_INWESTOR, PLAN_PRO, PLAN_COMP})
FULL_ALERT_PLANS = frozenset({PLAN_TRIAL, PLAN_INWESTOR, PLAN_PRO, PLAN_COMP})
INBOUND_PLANS = FULL_ALERT_PLANS
PDF_INCLUDED_PLANS = frozenset({PLAN_PRO, PLAN_COMP})
TEAM_PLANS = frozenset({PLAN_PRO, PLAN_COMP})


class PlanError(ValueError):
    """Nie można przełączyć planu abonamentu."""


def catalog_payload() -> dict:
    from app.config import paynow_enabled

    enabled = paynow_enabled()
    return {
        "payments_mode": PAYMENTS_MODE if enabled else "pending",
        "payments_note": PAYMENTS_NOTE if enabled else PAYMENTS_PENDING_NOTE,
        "paynow_enabled": enabled,
        "currency": "PLN",
        "prices_are_gross": True,
        "trial_days": TRIAL_DAYS,
        "report_pdf_price_pln": PRICE_REPORT_PDF,
        "items": [dict(item) for item in PLAN_CATALOG],
        "products": [dict(item) for item in PRODUCTS.values()],
        "path_label": "Darmowy · Start 49 zł · Inwestor 99 zł · Pro 199 zł",
    }


def product_by_code(code: str | None) -> dict | None:
    key = (code or "").strip().lower()
    item = PRODUCTS.get(key)
    return dict(item) if item else None


def paid_window(now: datetime | None = None, days: int = PERIOD_MONTH_DAYS) -> tuple[datetime, datetime]:
    start = aware(now or datetime.now(timezone.utc))
    return start, start + timedelta(days=int(days))


def normalize_plan_code(value: str | None) -> str:
    code = (value or "").strip().lower()
    if code in {PLAN_PROMO, PLAN_REGULAR}:
        return PLAN_INWESTOR
    if code in {PLAN_TRIAL, PLAN_FREE, PLAN_START, PLAN_INWESTOR, PLAN_PRO, PLAN_COMP}:
        return code
    if not code:
        return PLAN_TRIAL
    return PLAN_FREE


def entitlements(subscriber: dict | None, now: datetime | None = None) -> dict:
    """Jedno źródło uprawnień i limitów dla konta albo zapisu abonamentu."""
    current = aware(now or datetime.now(timezone.utc))
    if not subscriber:
        return _entitlement_view(PLAN_FREE, active=True, paid=False, trial=False)
    status = plan_status(subscriber, now=current)
    effective = status["effective_plan"]
    paid = bool(status.get("paid_active"))
    trial = bool(status.get("trial_active"))
    view = _entitlement_view(effective, active=True, paid=paid, trial=trial)
    view["plan_code"] = status["plan_code"]
    view["effective_plan"] = effective
    view["plan_name"] = status["plan_name"]
    view["ends_at"] = status.get("ends_at")
    view["days_remaining"] = status.get("days_remaining")
    return view


def plan_status(subscriber: dict, now: datetime | None = None) -> dict:
    """Bieżący plan, okres i uprawnienie do alertów."""
    current = aware(now or datetime.now(timezone.utc))
    stored = normalize_plan_code(subscriber.get("plan_code"))
    promo_used = bool(
        subscriber.get("inwestor_promo_used")
        if subscriber.get("inwestor_promo_used") is not None
        else subscriber.get("promo_used")
    )
    trial = trial_status(
        subscriber.get("trial_started_at"),
        subscriber.get("trial_ends_at"),
        now=current,
    )
    paid = _paid_window_status(subscriber, stored, current)
    if stored == PLAN_COMP and paid["active"]:
        view = _comp_status(subscriber, paid, current)
        effective = PLAN_COMP
    elif stored in {PLAN_START, PLAN_INWESTOR, PLAN_PRO} and paid["active"]:
        view = paid
        effective = stored
    elif trial.get("active") and stored in {PLAN_TRIAL, PLAN_FREE, ""}:
        view = _trial_plan_status(trial, current)
        effective = PLAN_TRIAL
    elif stored in {PLAN_START, PLAN_INWESTOR, PLAN_PRO, PLAN_COMP} and not paid["active"]:
        view = _free_status(ended_paid=paid, previous=stored)
        effective = PLAN_FREE
    elif trial.get("state") == "ended" or stored == PLAN_FREE:
        view = _free_status()
        effective = PLAN_FREE
    elif trial.get("state") == "none":
        view = _trial_plan_status(trial, current)
        effective = PLAN_TRIAL
    else:
        view = _free_status()
        effective = PLAN_FREE

    promo_available = not promo_used
    view["billing_period"] = subscriber.get("billing_period") or "month"
    next_charge = _next_charge(view, effective, promo_available)
    features = _entitlement_view(
        effective,
        active=True,
        paid=effective in PAID_PLANS,
        trial=effective == PLAN_TRIAL,
    )
    view.update(
        {
            "effective_plan": effective,
            "promo_used": promo_used,
            "inwestor_promo_used": promo_used,
            "promo_available": promo_available,
            "inwestor_promo_available": promo_available,
            "next_charge_pln": next_charge["amount_pln"],
            "next_charge_at": next_charge["at"],
            "next_plan_code": next_charge["plan_code"],
            "next_product_code": next_charge["product_code"],
            "next_charge_label": next_charge["label"],
            "can_activate_promo": promo_available,
            "can_activate_regular": True,
            "alerts_enabled": bool(features["alerts"]),
            "paid_active": effective in PAID_PLANS,
            "trial_active": effective == PLAN_TRIAL,
            "payments_mode": catalog_payload()["payments_mode"],
            "payments_note": catalog_payload()["payments_note"],
            "trial": trial,
            "entitlements": features,
            "billing_period": subscriber.get("billing_period") or "month",
        }
    )
    return view


def assert_can_activate(subscriber: dict, target: str, now: datetime | None = None) -> str:
    raw = (target or "").strip().lower()
    aliases = {
        "promo": PRODUCT_INWESTOR_PROMO,
        "regular": PRODUCT_INWESTOR_MONTH,
        PLAN_INWESTOR: PRODUCT_INWESTOR_MONTH,
        PLAN_START: PRODUCT_START_MONTH,
        PLAN_PRO: PRODUCT_PRO_MONTH,
    }
    code = aliases.get(raw, raw)
    product = product_by_code(code)
    if product is None or product["kind"] != "subscription":
        raise PlanError("W trybie testowym można aktywować Start, Inwestor albo Pro.")
    status = plan_status(subscriber, now=now)
    if product.get("promo"):
        if status["promo_used"]:
            raise PlanError("Promocyjne pierwsze 30 dni planu Inwestor za 49 zł zostało już wykorzystane.")
        return PRODUCT_INWESTOR_PROMO
    return product["code"]


def alerts_allowed(subscriber: dict, now: datetime | None = None) -> bool:
    return bool(entitlements(subscriber, now=now)["alerts"])


def feature_allowed(subscriber: dict | None, feature: str, now: datetime | None = None) -> bool:
    return bool(entitlements(subscriber, now=now).get(feature))


def _entitlement_view(effective: str, *, active: bool, paid: bool, trial: bool) -> dict:
    plan = effective if effective in {
        PLAN_FREE, PLAN_TRIAL, PLAN_START, PLAN_INWESTOR, PLAN_PRO, PLAN_COMP
    } else PLAN_FREE
    full = plan in FULL_ALERT_PLANS or plan == PLAN_COMP
    start_or_better = plan in {PLAN_START, PLAN_INWESTOR, PLAN_PRO, PLAN_COMP, PLAN_TRIAL}
    unlimited_analyses = start_or_better
    max_gminy = None if full else (START_MAX_GMINY if plan == PLAN_START else 0)
    return {
        "effective_plan": plan,
        "paid": paid,
        "trial": trial,
        "parcel_analyses_unlimited": unlimited_analyses,
        "parcel_analyses_monthly_limit": None if unlimited_analyses else FREE_ANALYSES_PER_MONTH,
        "rcn_comparison": True,
        "tender_list": True,
        "tender_okazje": start_or_better,
        "listing_evaluation": start_or_better,
        "market_listings": start_or_better,
        "alerts": start_or_better,
        "alerts_tenders": start_or_better,
        "alerts_market": start_or_better,
        "alerts_plans": start_or_better,
        "inbound_email": plan in INBOUND_PLANS,
        "telegram": start_or_better,
        "pdf_reports_unlimited": plan in PDF_INCLUDED_PLANS,
        "pdf_report_purchase": True,
        "team": plan in TEAM_PLANS,
        "team_invites_ready": False,
        "team_max_users": PRO_MAX_USERS if plan in TEAM_PLANS else 1,
        "max_gminy": max_gminy,
        "upgrade_plan": _upgrade_plan(plan),
    }


def _upgrade_plan(plan: str) -> str | None:
    if plan in {PLAN_FREE, PLAN_TRIAL}:
        return PLAN_INWESTOR
    if plan == PLAN_START:
        return PLAN_INWESTOR
    if plan == PLAN_INWESTOR:
        return PLAN_PRO
    return None


def _paid_window_status(subscriber: dict, plan_code: str, now: datetime) -> dict:
    catalog = _PLAN_BY_CODE.get(plan_code) or _PLAN_BY_CODE[PLAN_INWESTOR]
    started = subscriber.get("paid_started_at")
    ends = subscriber.get("paid_ends_at")
    started_at = aware(started) if started is not None else None
    ends_at = aware(ends) if ends is not None else None
    period = (subscriber.get("billing_period") or "month").strip().lower()
    price = catalog.get("price_year_pln") if period == "year" else catalog.get("price_pln")
    if plan_code == PLAN_COMP:
        price = 0
    if started_at is None or ends_at is None:
        return {
            "plan_code": plan_code,
            "plan_name": catalog["name"],
            "short_name": catalog.get("short_name") or catalog["name"],
            "state": "ended",
            "active": False,
            "days_remaining": 0,
            "started_at": None,
            "ends_at": None,
            "price_pln": price or 0,
            "message": f"{catalog['name']} nie ma ustawionego okresu.",
        }
    if now >= ends_at:
        return {
            "plan_code": plan_code,
            "plan_name": catalog["name"],
            "short_name": catalog.get("short_name") or catalog["name"],
            "state": "ended",
            "active": False,
            "days_remaining": 0,
            "started_at": started_at.isoformat(),
            "ends_at": ends_at.isoformat(),
            "price_pln": price or 0,
            "message": (
                f"{catalog['name']} zakończył się. Konto wraca do planu Darmowy. "
                "Kolejny okres można opłacić w cenniku."
            ),
        }
    seconds = (ends_at - now).total_seconds()
    days = max(1, math.ceil(seconds / 86400))
    return {
        "plan_code": plan_code,
        "plan_name": catalog["name"],
        "short_name": catalog.get("short_name") or catalog["name"],
        "state": "active",
        "active": True,
        "days_remaining": days,
        "started_at": started_at.isoformat(),
        "ends_at": ends_at.isoformat(),
        "price_pln": price or 0,
        "message": (
            f"{catalog['name']} jest aktywny. {_days_sentence(days)} "
            f"(do {pl_date(ends_at)}). Płatność nie odnawia się automatycznie."
        ),
    }


def _comp_status(subscriber: dict, paid: dict, now: datetime) -> dict:
    catalog = _PLAN_BY_CODE[PLAN_COMP]
    return {
        **paid,
        "plan_code": PLAN_COMP,
        "plan_name": catalog["name"],
        "short_name": catalog["short_name"],
        "price_pln": 0,
        "message": (
            f"Przyznany dostęp Pro jest aktywny. {_days_sentence(paid['days_remaining'])} "
            f"(do {_display_date(paid.get('ends_at'))})."
        ),
    }


def _trial_plan_status(trial: dict, now: datetime) -> dict:
    catalog = _PLAN_BY_CODE[PLAN_TRIAL]
    active = bool(trial.get("active"))
    ends_at = trial.get("ends_at")
    if trial.get("state") == "none":
        message = "Okres próbny jeszcze się nie rozpoczął."
        state = "none"
    elif active:
        message = (
            f"Trial 7 dni jest aktywny i daje funkcje planu Inwestor. {_days_sentence(trial['days_remaining'])} "
            f"(do {_display_date(ends_at)}). Potem konto przechodzi na plan Darmowy, chyba że zostanie opłacony okres."
        )
        state = "active"
    else:
        message = (
            "Trial 7 dni się zakończył. Konto jest na planie Darmowy: 5 analiz działek w miesiącu, bez alertów."
        )
        state = "ended"
    return {
        "plan_code": PLAN_TRIAL,
        "plan_name": catalog["name"],
        "short_name": catalog["short_name"],
        "state": state,
        "active": active,
        "days_remaining": int(trial.get("days_remaining") or 0),
        "started_at": trial.get("started_at"),
        "ends_at": ends_at,
        "price_pln": 0,
        "message": message,
    }


def _free_status(*, ended_paid: dict | None = None, previous: str | None = None) -> dict:
    catalog = _PLAN_BY_CODE[PLAN_FREE]
    extra = ""
    if ended_paid and previous:
        extra = f" Poprzedni plan {(_PLAN_BY_CODE.get(previous) or {}).get('name') or previous} się zakończył."
    return {
        "plan_code": PLAN_FREE,
        "plan_name": catalog["name"],
        "short_name": catalog["short_name"],
        "state": "active",
        "active": True,
        "days_remaining": 0,
        "started_at": None,
        "ends_at": ended_paid.get("ends_at") if ended_paid else None,
        "price_pln": 0,
        "message": (
            "Plan Darmowy: do 5 analiz działek w miesiącu kalendarzowym, lista przetargów bez okazji, bez alertów."
            + extra
        ),
    }


def _days_sentence(days: int) -> str:
    phrase = days_left_phrase(days)
    return phrase[:1].upper() + phrase[1:]


def _next_charge(view: dict, effective: str, promo_available: bool) -> dict:
    at = view.get("ends_at") if view.get("state") == "active" and effective != PLAN_FREE else None
    when = f" ({_display_date(at)})" if at else ""
    if effective == PLAN_COMP:
        return {
            "amount_pln": 0,
            "plan_code": PLAN_COMP,
            "product_code": None,
            "at": at,
            "label": f"dostęp przyznany{when}",
        }
    if effective == PLAN_START:
        period_year = (view.get("billing_period") or "") == "year"
        amount = PRICE_START_YEAR if period_year else PRICE_START_MONTH
        product = PRODUCT_START_YEAR if period_year else PRODUCT_START_MONTH
        return {
            "amount_pln": amount,
            "plan_code": PLAN_START,
            "product_code": product,
            "at": at,
            "label": f"{amount} zł za kolejny okres Start{when}",
        }
    if effective == PLAN_PRO:
        return {
            "amount_pln": PRICE_PRO_MONTH,
            "plan_code": PLAN_PRO,
            "product_code": PRODUCT_PRO_MONTH,
            "at": at,
            "label": f"199 zł za kolejne 30 dni Pro{when}",
        }
    if effective == PLAN_INWESTOR:
        return {
            "amount_pln": PRICE_INWESTOR_MONTH,
            "plan_code": PLAN_INWESTOR,
            "product_code": PRODUCT_INWESTOR_MONTH,
            "at": at,
            "label": f"99 zł za kolejne 30 dni Inwestor{when}",
        }
    if promo_available:
        return {
            "amount_pln": PRICE_INWESTOR_PROMO,
            "plan_code": PLAN_INWESTOR,
            "product_code": PRODUCT_INWESTOR_PROMO,
            "at": at,
            "label": f"49 zł za pierwsze 30 dni Inwestor{when}",
        }
    return {
        "amount_pln": PRICE_INWESTOR_MONTH,
        "plan_code": PLAN_INWESTOR,
        "product_code": PRODUCT_INWESTOR_MONTH,
        "at": at,
        "label": f"99 zł za 30 dni Inwestor{when}",
    }


def _display_date(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return pl_date(value)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    return pl_date(parsed)


__all__ = [
    "PLAN_CATALOG",
    "PLAN_COMP",
    "PLAN_FREE",
    "PLAN_INWESTOR",
    "PLAN_PRO",
    "PLAN_PROMO",
    "PLAN_REGULAR",
    "PLAN_START",
    "PLAN_TRIAL",
    "PAYMENTS_NOTE",
    "PAYMENTS_PENDING_NOTE",
    "PRODUCTS",
    "PlanError",
    "alerts_allowed",
    "assert_can_activate",
    "catalog_payload",
    "entitlements",
    "feature_allowed",
    "paid_window",
    "plan_status",
    "product_by_code",
    "trial_window",
]
