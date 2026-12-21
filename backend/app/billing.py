"""Płatności Stripe w PLN: subskrypcja kartą oraz jednorazowy dostęp BLIK / Przelewy24."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import (
    public_base_url,
    stripe_enabled,
    stripe_first_month_coupon_id,
    stripe_onetime_payment_methods,
    stripe_price_id_monthly,
)
from app.db import (
    apply_paid_access,
    checkout_session_seen,
    claim_webhook_event,
    get_subscriber_for_user,
    get_user_by_id,
    get_user_by_stripe_customer_id,
    get_user_by_stripe_subscription_id,
    set_user_stripe_customer,
    update_user_billing,
    webhook_event_seen,
)
from app.email_service import send_payment_confirmation_email
from app.plans import PAID_PERIOD_DAYS, PLAN_PROMO, PLAN_REGULAR, PROMO_PRICE_PLN, REGULAR_PRICE_PLN
from app.stripe_client import StripeError, stripe_request
from app.trial import aware

log = logging.getLogger(__name__)

MODE_SUBSCRIPTION = "subscription"
MODE_ONETIME = "onetime_30d"
MODE_TRIAL = "trial"

STATUS_TRIAL = "trial"
STATUS_ACTIVE = "active"
STATUS_PAST_DUE = "past_due"
STATUS_CANCELED = "canceled"
STATUS_EXPIRED = "expired"

REGULAR_AMOUNT_GROSZY = REGULAR_PRICE_PLN * 100
PROMO_AMOUNT_GROSZY = PROMO_PRICE_PLN * 100
FIRST_MONTH_DISCOUNT_GROSZY = (REGULAR_PRICE_PLN - PROMO_PRICE_PLN) * 100
FALLBACK_COUPON_ID = "radar_first_month_100zl"
PRODUCT_NAME = "Ar — Radar gruntów"

PENDING_NOTE = "Płatności online są w trakcie aktywacji."
LIVE_NOTE = (
    "Płatność kartą odnawia dostęp automatycznie. BLIK i Przelewy24 opłacają 30 dni bez auto-odnowienia."
)


class BillingError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def payments_mode() -> str:
    return "live" if stripe_enabled() else "pending"


def payments_note() -> str:
    return LIVE_NOTE if stripe_enabled() else PENDING_NOTE


def billing_config_payload(user: dict | None = None) -> dict:
    payload = {
        "stripe_enabled": stripe_enabled(),
        "currency": "PLN",
        "first_month_price_pln": PROMO_PRICE_PLN,
        "regular_price_pln": REGULAR_PRICE_PLN,
        "first_month_discount_pln": REGULAR_PRICE_PLN - PROMO_PRICE_PLN,
        "onetime_period_days": PAID_PERIOD_DAYS,
        "payments_mode": payments_mode(),
        "payments_note": payments_note(),
        "subscription_label": "Subskrypcja kartą (auto-odnowienie)",
        "onetime_label": "Opłać 30 dni: BLIK / Przelewy24",
    }
    if user is None:
        payload.update(
            {
                "authenticated": False,
                "billing_status": None,
                "billing_mode": None,
                "paid_until": None,
                "eligible_for_first_month_promo": True,
                "has_stripe_customer": False,
                "has_active_subscription": False,
            }
        )
        return payload
    fresh = get_user_by_id(user["id"]) or user
    subscriber = None
    try:
        subscriber = get_subscriber_for_user(fresh)
    except Exception:
        subscriber = None
    view = account_billing_view(fresh, subscriber)
    payload.update(view)
    payload["authenticated"] = True
    return payload


def account_billing_view(user: dict, subscriber: dict | None = None, now: datetime | None = None) -> dict:
    current = aware(now or datetime.now(timezone.utc))
    paid_until = user.get("paid_until")
    paid_until_aware = aware(paid_until) if paid_until is not None else None
    promo_used = bool(user.get("has_used_first_month_promo")) or bool(
        subscriber and subscriber.get("promo_used")
    )
    status = (user.get("billing_status") or STATUS_TRIAL).strip() or STATUS_TRIAL
    mode = (user.get("billing_mode") or MODE_TRIAL).strip() or MODE_TRIAL
    paid_active = paid_until_aware is not None and paid_until_aware > current
    if status == STATUS_ACTIVE and not paid_active and paid_until_aware is not None:
        status = STATUS_EXPIRED
    if status == STATUS_TRIAL and paid_active:
        status = STATUS_ACTIVE
    has_subscription = bool(user.get("stripe_subscription_id")) and mode == MODE_SUBSCRIPTION and status in {
        STATUS_ACTIVE,
        STATUS_PAST_DUE,
    }
    return {
        "billing_status": status,
        "billing_mode": mode,
        "paid_until": paid_until_aware.isoformat() if paid_until_aware else None,
        "eligible_for_first_month_promo": not promo_used,
        "has_stripe_customer": bool(user.get("stripe_customer_id")),
        "has_active_subscription": has_subscription,
        "status_label": _status_label(status, mode, paid_until_aware, paid_active, subscriber, current),
    }


def create_checkout_session(user: dict, mode: str) -> dict:
    if not stripe_enabled():
        raise BillingError(PENDING_NOTE, status_code=503)
    cleaned = (mode or "").strip().lower()
    if cleaned not in {MODE_SUBSCRIPTION, MODE_ONETIME}:
        raise BillingError("Wybierz subskrypcję kartą albo dostęp na 30 dni.")
    fresh = get_user_by_id(user["id"]) or user
    subscriber = get_subscriber_for_user(fresh)
    promo = _eligible_for_promo(fresh, subscriber)
    customer_id = _ensure_customer(fresh)
    base = public_base_url()
    params: dict[str, Any] = {
        "mode": "subscription" if cleaned == MODE_SUBSCRIPTION else "payment",
        "customer": customer_id,
        "success_url": f"{base}/?payment=success&session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{base}/?payment=cancelled",
        "locale": "pl",
        "billing_address_collection": "auto",
        "tax_id_collection": {"enabled": True},
        "customer_update": {"address": "auto", "name": "auto"},
        "metadata": {
            "user_id": str(fresh["id"]),
            "billing_mode": cleaned,
            "is_first_month_promo": "true" if promo else "false",
        },
        "client_reference_id": str(fresh["id"]),
    }
    if cleaned == MODE_SUBSCRIPTION:
        params["payment_method_types"] = ["card"]
        params["line_items"] = [_subscription_line_item()]
        params["subscription_data"] = {
            "metadata": {
                "user_id": str(fresh["id"]),
                "billing_mode": MODE_SUBSCRIPTION,
                "is_first_month_promo": "true" if promo else "false",
            }
        }
        if promo:
            params["discounts"] = [{"coupon": _first_month_coupon_id()}]
    else:
        amount = PROMO_AMOUNT_GROSZY if promo else REGULAR_AMOUNT_GROSZY
        params["payment_method_types"] = stripe_onetime_payment_methods()
        params["line_items"] = [_onetime_line_item(amount, promo)]
        params["payment_intent_data"] = {
            "metadata": {
                "user_id": str(fresh["id"]),
                "billing_mode": MODE_ONETIME,
                "is_first_month_promo": "true" if promo else "false",
            }
        }
    try:
        session = stripe_request("POST", "/v1/checkout/sessions", params)
    except StripeError as exc:
        raise BillingError("Nie udało się uruchomić płatności.", status_code=502) from exc
    url = session.get("url")
    session_id = session.get("id")
    if not url or not session_id:
        raise BillingError("Nie udało się uruchomić płatności.", status_code=502)
    return {"checkout_url": url, "session_id": session_id}


def create_portal_session(user: dict) -> dict:
    if not stripe_enabled():
        raise BillingError(PENDING_NOTE, status_code=503)
    fresh = get_user_by_id(user["id"]) or user
    customer_id = fresh.get("stripe_customer_id")
    if not customer_id:
        raise BillingError("Brak powiązanego klienta płatności. Najpierw należy opłacić dostęp.")
    try:
        session = stripe_request(
            "POST",
            "/v1/billing_portal/sessions",
            {"customer": customer_id, "return_url": f"{public_base_url()}/"},
        )
    except StripeError as exc:
        raise BillingError("Nie udało się otworzyć panelu subskrypcji i faktur.", status_code=502) from exc
    url = session.get("url")
    if not url:
        raise BillingError("Nie udało się otworzyć panelu subskrypcji i faktur.", status_code=502)
    return {"portal_url": url}


def handle_webhook_event(event: dict) -> dict:
    event_id = str(event.get("id") or "").strip()
    event_type = str(event.get("type") or "").strip()
    if not event_id or not event_type:
        raise BillingError("Zdarzenie płatności jest niekompletne.", status_code=400)
    if webhook_event_seen(event_id):
        return {"ok": True, "duplicate": True, "event_id": event_id}
    data_object = ((event.get("data") or {}).get("object")) or {}
    result = {"ok": True, "duplicate": False, "event_id": event_id, "handled": False}
    if event_type in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
        result.update(_handle_checkout_event(event_id, event_type, data_object))
    elif event_type == "invoice.paid":
        result.update(_handle_invoice_paid(event_id, event_type, data_object))
    elif event_type == "invoice.payment_failed":
        result.update(_handle_invoice_failed(event_id, event_type, data_object))
    elif event_type in {"customer.subscription.updated", "customer.subscription.deleted"}:
        result.update(_handle_subscription_event(event_id, event_type, data_object))
    else:
        claim_webhook_event(event_id, event_type)
        result["ignored"] = True
        return result
    if not webhook_event_seen(event_id):
        claim_webhook_event(event_id, event_type)
    return result


def _handle_checkout_event(event_id: str, event_type: str, session: dict) -> dict:
    payment_status = str(session.get("payment_status") or "").strip().lower()
    if event_type == "checkout.session.completed" and payment_status not in {"paid", "no_payment_required"}:
        return {"handled": False, "pending": True}
    session_id = str(session.get("id") or "").strip()
    if session_id and checkout_session_seen(session_id):
        return {"handled": True, "duplicate_session": True}
    user = _user_from_checkout(session)
    if user is None:
        log.warning("Webhook płatności nie znalazł konta dla sesji Checkout.")
        return {"handled": False, "missing_user": True}
    metadata = session.get("metadata") or {}
    mode = str(metadata.get("billing_mode") or "").strip() or (
        MODE_SUBSCRIPTION if session.get("mode") == "subscription" else MODE_ONETIME
    )
    promo = str(metadata.get("is_first_month_promo") or "").strip().lower() == "true"
    subscriber = get_subscriber_for_user(user)
    if not promo:
        promo = _eligible_for_promo(user, subscriber) and _session_looks_promotional(session, mode)
    now = datetime.now(timezone.utc)
    customer_id = _id_of(session.get("customer")) or user.get("stripe_customer_id")
    subscription_id = _id_of(session.get("subscription"))
    if mode == MODE_SUBSCRIPTION:
        paid_until = _subscription_period_end(subscription_id) or (now + timedelta(days=PAID_PERIOD_DAYS))
        plan_code = PLAN_PROMO if promo or not (subscriber and subscriber.get("promo_used")) else PLAN_REGULAR
        if promo:
            plan_code = PLAN_PROMO
        elif subscriber and subscriber.get("promo_used"):
            plan_code = PLAN_REGULAR
        applied = apply_paid_access(
            user_id=user["id"],
            subscriber_id=None if subscriber is None else subscriber["id"],
            billing_status=STATUS_ACTIVE,
            billing_mode=MODE_SUBSCRIPTION,
            paid_until=paid_until,
            paid_started_at=now,
            plan_code=plan_code,
            promo_used=True,
            stripe_customer_id=customer_id,
            stripe_subscription_id=subscription_id,
            checkout_session_id=session_id or None,
            event_id=event_id,
            event_type=event_type,
        )
    else:
        current_until = user.get("paid_until")
        base = now
        if current_until is not None:
            current_aware = aware(current_until)
            if current_aware > base:
                base = current_aware
        paid_until = base + timedelta(days=PAID_PERIOD_DAYS)
        plan_code = PLAN_PROMO if promo else PLAN_REGULAR
        applied = apply_paid_access(
            user_id=user["id"],
            subscriber_id=None if subscriber is None else subscriber["id"],
            billing_status=STATUS_ACTIVE,
            billing_mode=MODE_ONETIME,
            paid_until=paid_until,
            paid_started_at=now,
            plan_code=plan_code,
            promo_used=True,
            stripe_customer_id=customer_id,
            checkout_session_id=session_id or None,
            event_id=event_id,
            event_type=event_type,
        )
    if applied.get("applied"):
        _send_confirmation(user.get("email"), mode, applied["user"].get("paid_until"), promo)
        return {"handled": True, "activated": True, "billing_mode": mode}
    return {"handled": True, "duplicate_session": True}


def _handle_invoice_paid(event_id: str, event_type: str, invoice: dict) -> dict:
    user = _user_from_invoice(invoice)
    if user is None:
        return {"handled": False, "missing_user": True}
    subscription_id = _id_of(invoice.get("subscription")) or user.get("stripe_subscription_id")
    paid_until = _period_end_from_invoice(invoice) or _subscription_period_end(subscription_id)
    if paid_until is None:
        paid_until = datetime.now(timezone.utc) + timedelta(days=PAID_PERIOD_DAYS)
    current_until = user.get("paid_until")
    if current_until is not None and aware(current_until) > aware(paid_until):
        paid_until = aware(current_until)
    subscriber = get_subscriber_for_user(user)
    promo_used = True
    plan_code = PLAN_REGULAR
    if subscriber and subscriber.get("plan_code") == PLAN_PROMO and not _invoice_is_renewal(invoice):
        plan_code = PLAN_PROMO
    applied = apply_paid_access(
        user_id=user["id"],
        subscriber_id=None if subscriber is None else subscriber["id"],
        billing_status=STATUS_ACTIVE,
        billing_mode=MODE_SUBSCRIPTION,
        paid_until=paid_until,
        paid_started_at=datetime.now(timezone.utc),
        plan_code=plan_code,
        promo_used=promo_used,
        stripe_customer_id=_id_of(invoice.get("customer")) or user.get("stripe_customer_id"),
        stripe_subscription_id=subscription_id,
        event_id=event_id,
        event_type=event_type,
    )
    if applied.get("applied") and _invoice_is_renewal(invoice):
        _send_confirmation(user.get("email"), MODE_SUBSCRIPTION, paid_until, False)
    return {"handled": True, "activated": bool(applied.get("applied"))}


def _handle_invoice_failed(event_id: str, event_type: str, invoice: dict) -> dict:
    user = _user_from_invoice(invoice)
    if user is None:
        claim_webhook_event(event_id, event_type)
        return {"handled": False, "missing_user": True}
    update_user_billing(user["id"], billing_status=STATUS_PAST_DUE)
    claim_webhook_event(event_id, event_type)
    return {"handled": True, "billing_status": STATUS_PAST_DUE}


def _handle_subscription_event(event_id: str, event_type: str, subscription: dict) -> dict:
    user = _user_from_subscription(subscription)
    if user is None:
        claim_webhook_event(event_id, event_type)
        return {"handled": False, "missing_user": True}
    stripe_status = str(subscription.get("status") or "").strip().lower()
    period_end = _unix_to_datetime(subscription.get("current_period_end"))
    deleted = event_type == "customer.subscription.deleted" or stripe_status in {"canceled", "incomplete_expired"}
    if deleted:
        status = STATUS_CANCELED
        paid_until = period_end or user.get("paid_until")
        now = datetime.now(timezone.utc)
        if paid_until is not None and aware(paid_until) <= now:
            status = STATUS_EXPIRED
        update_user_billing(
            user["id"],
            billing_status=status,
            billing_mode=MODE_SUBSCRIPTION,
            paid_until=paid_until,
            stripe_subscription_id=_id_of(subscription.get("id")),
        )
        subscriber = get_subscriber_for_user(user)
        if subscriber and paid_until is not None:
            apply_paid_access(
                user_id=user["id"],
                subscriber_id=subscriber["id"],
                billing_status=status,
                billing_mode=MODE_SUBSCRIPTION,
                paid_until=paid_until,
                paid_started_at=subscriber.get("paid_started_at") or datetime.now(timezone.utc),
                plan_code=subscriber.get("plan_code") or PLAN_REGULAR,
                promo_used=bool(subscriber.get("promo_used")),
                stripe_subscription_id=_id_of(subscription.get("id")),
            )
    else:
        status = _map_subscription_status(stripe_status)
        update_user_billing(
            user["id"],
            billing_status=status,
            billing_mode=MODE_SUBSCRIPTION,
            paid_until=period_end,
            stripe_customer_id=_id_of(subscription.get("customer")),
            stripe_subscription_id=_id_of(subscription.get("id")),
        )
        if period_end is not None and status in {STATUS_ACTIVE, STATUS_PAST_DUE}:
            subscriber = get_subscriber_for_user(user)
            if subscriber:
                apply_paid_access(
                    user_id=user["id"],
                    subscriber_id=subscriber["id"],
                    billing_status=status,
                    billing_mode=MODE_SUBSCRIPTION,
                    paid_until=period_end,
                    paid_started_at=subscriber.get("paid_started_at") or datetime.now(timezone.utc),
                    plan_code=subscriber.get("plan_code") or PLAN_REGULAR,
                    promo_used=True,
                    stripe_subscription_id=_id_of(subscription.get("id")),
                )
    claim_webhook_event(event_id, event_type)
    return {"handled": True, "billing_status": STATUS_CANCELED if deleted else stripe_status}


def _ensure_customer(user: dict) -> str:
    existing = (user.get("stripe_customer_id") or "").strip()
    if existing:
        return existing
    try:
        customer = stripe_request(
            "POST",
            "/v1/customers",
            {
                "email": user["email"],
                "metadata": {"user_id": str(user["id"])},
                "preferred_locales": ["pl"],
            },
        )
    except StripeError as exc:
        raise BillingError("Nie udało się uruchomić płatności.", status_code=502) from exc
    customer_id = customer.get("id")
    if not customer_id:
        raise BillingError("Nie udało się uruchomić płatności.", status_code=502)
    set_user_stripe_customer(user["id"], customer_id)
    return customer_id


def _subscription_line_item() -> dict:
    price_id = stripe_price_id_monthly()
    if price_id:
        return {"price": price_id, "quantity": 1}
    return {
        "quantity": 1,
        "price_data": {
            "currency": "pln",
            "unit_amount": REGULAR_AMOUNT_GROSZY,
            "recurring": {"interval": "month"},
            "product_data": {"name": f"{PRODUCT_NAME} — subskrypcja miesięczna"},
        },
    }


def _onetime_line_item(amount: int, promo: bool) -> dict:
    label = (
        f"{PRODUCT_NAME} — pierwszy miesiąc (promocja)"
        if promo
        else f"{PRODUCT_NAME} — dostęp na 30 dni"
    )
    return {
        "quantity": 1,
        "price_data": {
            "currency": "pln",
            "unit_amount": amount,
            "product_data": {"name": label},
        },
    }


def _first_month_coupon_id() -> str:
    configured = stripe_first_month_coupon_id()
    if configured:
        return configured
    try:
        stripe_request("GET", f"/v1/coupons/{FALLBACK_COUPON_ID}")
        return FALLBACK_COUPON_ID
    except StripeError as exc:
        if exc.status_code not in {404, 400}:
            raise BillingError("Nie udało się uruchomić płatności.", status_code=502) from exc
    try:
        created = stripe_request(
            "POST",
            "/v1/coupons",
            {
                "id": FALLBACK_COUPON_ID,
                "amount_off": FIRST_MONTH_DISCOUNT_GROSZY,
                "currency": "pln",
                "duration": "once",
                "name": "Pierwszy miesiąc -100 zł",
            },
        )
        return created.get("id") or FALLBACK_COUPON_ID
    except StripeError:
        try:
            stripe_request("GET", f"/v1/coupons/{FALLBACK_COUPON_ID}")
            return FALLBACK_COUPON_ID
        except StripeError as exc:
            raise BillingError("Nie udało się uruchomić płatności.", status_code=502) from exc


def _eligible_for_promo(user: dict, subscriber: dict | None) -> bool:
    if user.get("has_used_first_month_promo"):
        return False
    if subscriber and subscriber.get("promo_used"):
        return False
    if user.get("paid_until") is not None:
        return False
    return True


def _session_looks_promotional(session: dict, mode: str) -> bool:
    amount = session.get("amount_total")
    if mode == MODE_ONETIME and amount is not None:
        try:
            return int(amount) == PROMO_AMOUNT_GROSZY
        except (TypeError, ValueError):
            return False
    return False


def _user_from_checkout(session: dict) -> dict | None:
    metadata = session.get("metadata") or {}
    user_id = metadata.get("user_id") or session.get("client_reference_id")
    if user_id:
        try:
            user = get_user_by_id(int(user_id))
            if user:
                return user
        except (TypeError, ValueError):
            pass
    customer_id = _id_of(session.get("customer"))
    if customer_id:
        return get_user_by_stripe_customer_id(customer_id)
    return None


def _user_from_invoice(invoice: dict) -> dict | None:
    subscription_id = _id_of(invoice.get("subscription"))
    if subscription_id:
        user = get_user_by_stripe_subscription_id(subscription_id)
        if user:
            return user
    customer_id = _id_of(invoice.get("customer"))
    if customer_id:
        return get_user_by_stripe_customer_id(customer_id)
    metadata = invoice.get("metadata") or {}
    user_id = metadata.get("user_id")
    if user_id:
        try:
            return get_user_by_id(int(user_id))
        except (TypeError, ValueError):
            return None
    return None


def _user_from_subscription(subscription: dict) -> dict | None:
    subscription_id = _id_of(subscription.get("id"))
    if subscription_id:
        user = get_user_by_stripe_subscription_id(subscription_id)
        if user:
            return user
    metadata = subscription.get("metadata") or {}
    user_id = metadata.get("user_id")
    if user_id:
        try:
            user = get_user_by_id(int(user_id))
            if user:
                return user
        except (TypeError, ValueError):
            pass
    customer_id = _id_of(subscription.get("customer"))
    if customer_id:
        return get_user_by_stripe_customer_id(customer_id)
    return None


def _subscription_period_end(subscription_id: str | None) -> datetime | None:
    if not subscription_id or not stripe_enabled():
        return None
    try:
        subscription = stripe_request("GET", f"/v1/subscriptions/{subscription_id}")
    except StripeError:
        return None
    return _unix_to_datetime(subscription.get("current_period_end"))


def _period_end_from_invoice(invoice: dict) -> datetime | None:
    lines = ((invoice.get("lines") or {}).get("data")) or []
    for line in lines:
        period = line.get("period") or {}
        end = _unix_to_datetime(period.get("end"))
        if end is not None:
            return end
    return _unix_to_datetime(invoice.get("period_end"))


def _invoice_is_renewal(invoice: dict) -> bool:
    reason = str(invoice.get("billing_reason") or "").strip()
    return reason in {"subscription_cycle", "subscription_update"}


def _map_subscription_status(stripe_status: str) -> str:
    if stripe_status in {"active", "trialing"}:
        return STATUS_ACTIVE
    if stripe_status in {"past_due", "unpaid"}:
        return STATUS_PAST_DUE
    if stripe_status in {"canceled", "incomplete_expired"}:
        return STATUS_CANCELED
    if stripe_status in {"incomplete"}:
        return STATUS_TRIAL
    return stripe_status or STATUS_ACTIVE


def _status_label(status, mode, paid_until, paid_active, subscriber, now) -> str:
    if paid_active and mode == MODE_ONETIME:
        stamp = paid_until.astimezone(timezone.utc).strftime("%d.%m.%Y") if paid_until else ""
        return f"dostęp na 30 dni do {stamp}" if stamp else "dostęp na 30 dni"
    if paid_active and mode == MODE_SUBSCRIPTION:
        return "aktywna subskrypcja"
    if status == STATUS_PAST_DUE:
        return "płatność subskrypcji jest zaległa"
    if status == STATUS_CANCELED and paid_active:
        return "subskrypcja anulowana, dostęp trwa do końca opłaconego okresu"
    if subscriber:
        trial_ends = subscriber.get("trial_ends_at")
        if trial_ends is not None and aware(trial_ends) > now and not paid_active:
            return "7-dniowy okres próbny"
    if status == STATUS_EXPIRED or (paid_until is not None and not paid_active):
        return "dostęp wygasł"
    return "7-dniowy okres próbny"


def _send_confirmation(email: str | None, mode: str, paid_until, promo: bool) -> None:
    if not email:
        return
    try:
        send_payment_confirmation_email(email, mode=mode, paid_until=paid_until, promo=promo)
    except Exception:
        log.warning("Potwierdzenie płatności nie zostało wysłane.")


def _id_of(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        raw = value.get("id")
        return str(raw) if raw else None
    text = str(value).strip()
    return text or None


def _unix_to_datetime(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None
