"""Rozliczenia Paynow: cennik, checkout, webhook i synchronizacja dostępu."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from app.config import paynow_enabled, paynow_env
from app.db import (
    credit_confirmed_paynow_payment,
    get_paynow_payment,
    get_paynow_payment_by_paynow_id,
    get_subscriber_for_user,
    get_user_by_id,
    insert_paynow_payment,
    list_paynow_payments_for_user,
    mark_paynow_payment_created,
    mark_paynow_payment_error,
    refresh_user_billing_status,
    update_paynow_payment_status,
)
from app.email_service import send_payment_confirmation_email
from app.paynow_service import (
    PAYMENT_STATUSES,
    PaynowError,
    create_payment,
    get_payment_status,
)
from app.plans import PAID_PERIOD_DAYS, PROMO_PRICE_PLN, REGULAR_PRICE_PLN
from app.trial import trial_status

log = logging.getLogger(__name__)

PROMO_AMOUNT_GROSZE = PROMO_PRICE_PLN * 100
REGULAR_AMOUNT_GROSZE = REGULAR_PRICE_PLN * 100
PROMO_DESCRIPTION = "Ar - Radar gruntów: dostęp na 30 dni (1. miesiąc promocyjny)"
REGULAR_DESCRIPTION = "Ar - Radar gruntów: dostęp na 30 dni"


class BillingError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def public_billing_config() -> dict:
    return {
        "paynow_enabled": paynow_enabled(),
        "paynow_env": paynow_env(),
        "currency": "PLN",
        "first_month_price_pln": PROMO_PRICE_PLN,
        "regular_price_pln": REGULAR_PRICE_PLN,
        "period_days": PAID_PERIOD_DAYS,
    }


def billing_config_for_user(user: dict | None) -> dict:
    payload = public_billing_config()
    if not user:
        return payload
    subscriber = None
    try:
        subscriber = get_subscriber_for_user(user)
    except Exception:
        subscriber = None
    trial_active = False
    if subscriber:
        trial_active = bool(
            trial_status(subscriber.get("trial_started_at"), subscriber.get("trial_ends_at")).get("active")
        )
    refreshed = refresh_user_billing_status(user["id"], trial_active=trial_active) or user
    paid_until = refreshed.get("paid_until")
    payload.update(
        {
            "billing_status": live_billing_status(refreshed, trial_active=trial_active),
            "paid_until": _iso(paid_until),
            "eligible_for_first_month_promo": eligible_for_promo(refreshed, subscriber),
            "payments": [_public_payment(item) for item in list_paynow_payments_for_user(user["id"])],
        }
    )
    return payload


def live_billing_status(user: dict, *, trial_active: bool) -> str:
    paid_until = user.get("paid_until")
    now = datetime.now(timezone.utc)
    if paid_until is not None:
        aware = paid_until if getattr(paid_until, "tzinfo", None) else paid_until.replace(tzinfo=timezone.utc)
        if aware > now:
            return "active"
        return "expired"
    if trial_active:
        return "trial"
    return "expired"


def eligible_for_promo(user: dict, subscriber: dict | None) -> bool:
    if user.get("has_used_first_month_promo"):
        return False
    if subscriber and subscriber.get("promo_used"):
        return False
    return True


def start_checkout(user: dict) -> dict:
    if not paynow_enabled():
        raise BillingError("Płatności online Paynow są w trakcie aktywacji.", status_code=503)
    subscriber = get_subscriber_for_user(user)
    promo = eligible_for_promo(user, subscriber)
    amount_grosze = PROMO_AMOUNT_GROSZE if promo else REGULAR_AMOUNT_GROSZE
    description = PROMO_DESCRIPTION if promo else REGULAR_DESCRIPTION
    external_id = str(uuid.uuid4())
    insert_paynow_payment(
        external_id=external_id,
        user_id=user["id"],
        amount_grosze=amount_grosze,
        is_first_month_promo=promo,
        status="NEW",
    )
    try:
        created = create_payment(
            amount_grosze=amount_grosze,
            external_id=external_id,
            description=description,
            buyer_email=user["email"],
        )
    except PaynowError as exc:
        mark_paynow_payment_error(external_id)
        raise BillingError(str(exc), status_code=502) from exc
    mark_paynow_payment_created(external_id, created["payment_id"], created["status"])
    return {
        "redirect_url": created["redirect_url"],
        "order_id": external_id,
        "amount_pln": amount_grosze // 100,
    }


def order_status_for_user(user: dict, order_id: str, *, refresh_remote: bool = True) -> dict:
    payment = get_paynow_payment(order_id)
    if payment is None or payment["user_id"] != user["id"]:
        raise BillingError("Nie znaleziono tej płatności.", status_code=404)
    if (
        refresh_remote
        and paynow_enabled()
        and payment.get("paynow_payment_id")
        and payment["status"] not in {"CONFIRMED", "REJECTED", "EXPIRED", "ERROR", "ABANDONED"}
    ):
        try:
            remote = get_payment_status(payment["paynow_payment_id"])
            apply_payment_status(
                external_id=payment["external_id"],
                status=remote["status"],
                paynow_payment_id=remote.get("payment_id"),
            )
            payment = get_paynow_payment(order_id) or payment
        except PaynowError:
            log.info("Status Paynow dla zamówienia %s nie został odświeżony.", order_id)
    user_row = get_user_by_id(user["id"]) or user
    return {
        "order_id": payment["external_id"],
        "status": payment["status"],
        "amount_pln": payment["amount_pln"],
        "paid_until": _iso(user_row.get("paid_until")),
        "billing_status": user_row.get("billing_status"),
    }


def handle_paynow_notification(payload: dict) -> dict:
    external_id = str(payload.get("externalId") or "").strip()
    payment_id = str(payload.get("paymentId") or "").strip() or None
    status = str(payload.get("status") or "").strip().upper()
    if status not in PAYMENT_STATUSES:
        raise BillingError("Nie rozpoznano statusu płatności.", status_code=400)
    payment = None
    if external_id:
        payment = get_paynow_payment(external_id)
    if payment is None and payment_id:
        payment = get_paynow_payment_by_paynow_id(payment_id)
    if payment is None:
        log.warning("Webhook Paynow bez znanego zamówienia.")
        return {"ok": True}
    apply_payment_status(
        external_id=payment["external_id"],
        status=status,
        paynow_payment_id=payment_id,
    )
    return {"ok": True}


def apply_payment_status(
    *,
    external_id: str,
    status: str,
    paynow_payment_id: str | None = None,
) -> dict | None:
    updated = update_paynow_payment_status(
        external_id,
        status,
        paynow_payment_id=paynow_payment_id,
    )
    if updated is None:
        return None
    if status == "CONFIRMED" or updated["status"] == "CONFIRMED":
        credited = credit_confirmed_paynow_payment(external_id, PAID_PERIOD_DAYS)
        if credited and credited.get("credited") and credited.get("user"):
            user = credited["user"]
            payment = credited["payment"]
            try:
                send_payment_confirmation_email(
                    user["email"],
                    amount_pln=payment["amount_pln"],
                    paid_until=user.get("paid_until"),
                )
            except Exception:
                log.warning("Potwierdzenie płatności nie zostało wysłane.")
        return credited
    return {"credited": False, "payment": updated}


def _public_payment(item: dict) -> dict:
    return {
        "order_id": item["external_id"],
        "date": item.get("created_at"),
        "amount_pln": item["amount_pln"],
        "amount_grosze": item["amount_grosze"],
        "status": item["status"],
        "is_first_month_promo": item["is_first_month_promo"],
    }


def _iso(value) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)
