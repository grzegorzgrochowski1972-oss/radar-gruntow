"""3-etapowy model abonamentu: trial, pierwszy miesiąc 199 zł, potem 299 zł/mies.

Płatny dostęp ustawia webhook Stripe. Przełączenie testowe zostaje tylko wtedy,
gdy STRIPE_SECRET_KEY nie jest jeszcze ustawiony.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from app.config import stripe_enabled
from app.trial import TRIAL_DAYS, aware, days_left_phrase, pl_date, trial_status, trial_window

PLAN_TRIAL = "trial"
PLAN_PROMO = "promo"
PLAN_REGULAR = "regular"

PROMO_PRICE_PLN = 199
REGULAR_PRICE_PLN = 299
PROMO_DISCOUNT_PLN = REGULAR_PRICE_PLN - PROMO_PRICE_PLN
PAID_PERIOD_DAYS = 30

PAYMENTS_MODE_PENDING = "pending"
PAYMENTS_MODE_LIVE = "live"
PAYMENTS_NOTE_PENDING = "Płatności online są w trakcie aktywacji."
PAYMENTS_NOTE_LIVE = (
    "Płatność kartą odnawia dostęp automatycznie. BLIK i Przelewy24 opłacają 30 dni bez auto-odnowienia."
)


def payments_mode() -> str:
    return PAYMENTS_MODE_LIVE if stripe_enabled() else PAYMENTS_MODE_PENDING


def payments_note() -> str:
    return PAYMENTS_NOTE_LIVE if stripe_enabled() else PAYMENTS_NOTE_PENDING


# Zgodność z wcześniejszymi wywołaniami: wartość liczona przy imporcie nie wystarczy,
# bo klucz Stripe może pojawić się w środowisku procesu.
PAYMENTS_MODE = PAYMENTS_MODE_PENDING
PAYMENTS_NOTE = PAYMENTS_NOTE_PENDING

PLAN_CATALOG = (
    {
        "code": PLAN_TRIAL,
        "step": 1,
        "name": "Trial 7 dni",
        "short_name": "Trial 7 dni (0 zł)",
        "price_pln": 0,
        "compare_at_pln": None,
        "discount_pln": None,
        "period_days": TRIAL_DAYS,
        "period_label": "7 dni",
        "price_label": "0 zł / 7 dni",
        "summary": "Pełny dostęp do funkcji i alertów Telegram przez 7 dni.",
        "features": [
            "Pełny dostęp do prześwietleń i kart działek",
            "Alerty Telegram o okazjach",
            "Bez opłaty na start",
        ],
    },
    {
        "code": PLAN_PROMO,
        "step": 2,
        "name": "Pierwszy miesiąc — promocja",
        "short_name": "Pierwszy miesiąc — promocja (199 zł zamiast 299 zł, -100 zł)",
        "price_pln": PROMO_PRICE_PLN,
        "compare_at_pln": REGULAR_PRICE_PLN,
        "discount_pln": PROMO_DISCOUNT_PLN,
        "period_days": PAID_PERIOD_DAYS,
        "period_label": "30 dni",
        "price_label": "199 zł zamiast 299 zł",
        "summary": "Jednorazowy rabat 100 zł na pierwszy płatny miesiąc. Potem 299 zł/mies.",
        "features": [
            "Ten sam pełny dostęp i alerty Telegram",
            "Rabat 100 zł tylko raz",
            "Okres ważności 30 dni",
        ],
    },
    {
        "code": PLAN_REGULAR,
        "step": 3,
        "name": "Plan regularny",
        "short_name": "Plan regularny (299 zł/mies.)",
        "price_pln": REGULAR_PRICE_PLN,
        "compare_at_pln": None,
        "discount_pln": None,
        "period_days": PAID_PERIOD_DAYS,
        "period_label": "miesiąc",
        "price_label": "299 zł / mies.",
        "summary": "Standardowa cena miesięczna po zakończeniu promocyjnego pierwszego miesiąca.",
        "features": [
            "Pełny dostęp i alerty Telegram",
            "Odnowienie co 30 dni",
            "Cena 299 zł za miesiąc",
        ],
    },
)

_PLAN_BY_CODE = {item["code"]: item for item in PLAN_CATALOG}


class PlanError(ValueError):
    """Nie można przełączyć etapu abonamentu."""


def catalog_payload() -> dict:
    return {
        "payments_mode": payments_mode(),
        "payments_note": payments_note(),
        "path": [PLAN_TRIAL, PLAN_PROMO, PLAN_REGULAR],
        "path_label": "0 zł → 199 zł → 299 zł/mies.",
        "items": [dict(item) for item in PLAN_CATALOG],
    }


def paid_window(now: datetime | None = None) -> tuple[datetime, datetime]:
    start = aware(now or datetime.now(timezone.utc))
    return start, start + timedelta(days=PAID_PERIOD_DAYS)


def normalize_plan_code(value: str | None) -> str:
    code = (value or "").strip().lower()
    if code in _PLAN_BY_CODE:
        return code
    return PLAN_TRIAL


def plan_status(subscriber: dict, now: datetime | None = None) -> dict:
    """Bieżący etap, uprawnienie do alertów i kolejna planowana opłata."""
    current = aware(now or datetime.now(timezone.utc))
    plan_code = normalize_plan_code(subscriber.get("plan_code"))
    promo_used = bool(subscriber.get("promo_used"))
    trial = trial_status(
        subscriber.get("trial_started_at"),
        subscriber.get("trial_ends_at"),
        now=current,
    )
    if plan_code in {PLAN_PROMO, PLAN_REGULAR}:
        view = _paid_status(subscriber, plan_code, current)
    else:
        view = _trial_plan_status(trial, current)
    promo_available = not promo_used
    next_charge = _next_charge(view, promo_available)
    can_activate_promo = promo_available
    can_activate_regular = promo_used and not (
        view["plan_code"] == PLAN_REGULAR and view["active"]
    )
    view.update(
        {
            "promo_used": promo_used,
            "promo_available": promo_available,
            "next_charge_pln": next_charge["amount_pln"],
            "next_charge_at": next_charge["at"],
            "next_plan_code": next_charge["plan_code"],
            "next_charge_label": next_charge["label"],
            "can_activate_promo": can_activate_promo,
            "can_activate_regular": can_activate_regular,
            "alerts_enabled": view["active"],
            "payments_mode": payments_mode(),
            "payments_note": payments_note(),
            "trial": trial,
        }
    )
    return view


def assert_can_activate(subscriber: dict, target: str, now: datetime | None = None) -> str:
    code = (target or "").strip().lower()
    if code not in {PLAN_PROMO, PLAN_REGULAR}:
        raise PlanError("Można aktywować pierwszy miesiąc za 199 zł albo plan regularny 299 zł/mies.")
    status = plan_status(subscriber, now=now)
    if code == PLAN_PROMO:
        if status["promo_used"]:
            raise PlanError("Promocyjny pierwszy miesiąc za 199 zł został już wykorzystany.")
        return PLAN_PROMO
    if not status["promo_used"]:
        raise PlanError(
            "Najpierw aktywuj pierwszy miesiąc za 199 zł. Potem możesz przejść na plan regularny 299 zł/mies."
        )
    if status["plan_code"] == PLAN_REGULAR and status["active"]:
        raise PlanError("Plan regularny 299 zł/mies. jest już aktywny.")
    return PLAN_REGULAR


def alerts_allowed(subscriber: dict, now: datetime | None = None) -> bool:
    return bool(plan_status(subscriber, now=now)["alerts_enabled"])


def _trial_plan_status(trial: dict, now: datetime) -> dict:
    catalog = _PLAN_BY_CODE[PLAN_TRIAL]
    active = bool(trial.get("active"))
    ends_at = trial.get("ends_at")
    if trial.get("state") == "none":
        message = "Okres próbny jeszcze się nie rozpoczął."
        state = "none"
    elif active:
        message = (
            f"Trial 7 dni jest aktywny. {_days_sentence(trial['days_remaining'])} "
            f"(do {_display_date(ends_at)}). Kolejna opłata: 199 zł za pierwszy miesiąc."
        )
        state = "active"
    else:
        message = (
            "Trial 7 dni się zakończył. Powiadomienia o okazjach nie są wysyłane. "
            "Możesz aktywować pierwszy miesiąc za 199 zł."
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


def _paid_status(subscriber: dict, plan_code: str, now: datetime) -> dict:
    catalog = _PLAN_BY_CODE[plan_code]
    started = subscriber.get("paid_started_at")
    ends = subscriber.get("paid_ends_at")
    started_at = aware(started) if started is not None else None
    ends_at = aware(ends) if ends is not None else None
    price = catalog["price_pln"]
    if started_at is None or ends_at is None:
        return {
            "plan_code": plan_code,
            "plan_name": catalog["name"],
            "short_name": catalog["short_name"],
            "state": "ended",
            "active": False,
            "days_remaining": 0,
            "started_at": None,
            "ends_at": None,
            "price_pln": price,
            "message": f"{catalog['name']} nie ma ustawionego okresu. Powiadomienia o okazjach nie są wysyłane.",
        }
    if now >= ends_at:
        follow = (
            "Możesz przejść na plan regularny 299 zł/mies."
            if plan_code == PLAN_PROMO
            else "Możesz odnowić plan regularny 299 zł/mies."
        )
        ended_verb = "zakończyła się" if plan_code == PLAN_PROMO else "zakończył się"
        ended_name = "Promocja pierwszego miesiąca" if plan_code == PLAN_PROMO else catalog["name"]
        return {
            "plan_code": plan_code,
            "plan_name": catalog["name"],
            "short_name": catalog["short_name"],
            "state": "ended",
            "active": False,
            "days_remaining": 0,
            "started_at": started_at.isoformat(),
            "ends_at": ends_at.isoformat(),
            "price_pln": price,
            "message": (
                f"{ended_name} {ended_verb}. Powiadomienia o okazjach nie są wysyłane. {follow}"
            ),
        }
    seconds = (ends_at - now).total_seconds()
    days = max(1, math.ceil(seconds / 86400))
    next_hint = (
        "Po tym okresie kolejna opłata to 299 zł/mies."
        if plan_code == PLAN_PROMO
        else "Kolejne odnowienie: 299 zł/mies."
    )
    active_name = "Promocja pierwszego miesiąca" if plan_code == PLAN_PROMO else catalog["name"]
    active_verb = "jest aktywna" if plan_code == PLAN_PROMO else "jest aktywny"
    return {
        "plan_code": plan_code,
        "plan_name": catalog["name"],
        "short_name": catalog["short_name"],
        "state": "active",
        "active": True,
        "days_remaining": days,
        "started_at": started_at.isoformat(),
        "ends_at": ends_at.isoformat(),
        "price_pln": price,
        "message": (
            f"{active_name} {active_verb}. {_days_sentence(days)} "
            f"(do {pl_date(ends_at)}). {next_hint}"
        ),
    }


def _days_sentence(days: int) -> str:
    phrase = days_left_phrase(days)
    return phrase[:1].upper() + phrase[1:]


def _next_charge(view: dict, promo_available: bool) -> dict:
    if promo_available:
        at = view.get("ends_at") if view.get("plan_code") == PLAN_TRIAL and view.get("active") else None
        when = f" ({_display_date(at)})" if at else ""
        return {
            "amount_pln": PROMO_PRICE_PLN,
            "plan_code": PLAN_PROMO,
            "at": at,
            "label": f"199 zł za pierwszy miesiąc{when}",
        }
    at = view.get("ends_at") if view.get("active") else None
    when = f" ({_display_date(at)})" if at else ""
    return {
        "amount_pln": REGULAR_PRICE_PLN,
        "plan_code": PLAN_REGULAR,
        "at": at,
        "label": f"299 zł/mies.{when}",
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


# Re-export for callers that start a new trial together with the plan row.
__all__ = [
    "PLAN_CATALOG",
    "PLAN_PROMO",
    "PLAN_REGULAR",
    "PLAN_TRIAL",
    "PAYMENTS_NOTE",
    "PAYMENTS_NOTE_LIVE",
    "PAYMENTS_NOTE_PENDING",
    "PlanError",
    "payments_mode",
    "payments_note",
    "alerts_allowed",
    "assert_can_activate",
    "catalog_payload",
    "paid_window",
    "plan_status",
    "trial_window",
]
