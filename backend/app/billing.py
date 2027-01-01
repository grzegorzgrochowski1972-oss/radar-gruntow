"""Rozliczenia Paynow: cennik, checkout, webhook i synchronizacja dostępu."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from app.config import paynow_enabled, paynow_env
from app.db import (
    credit_confirmed_paynow_payment,
    get_parcel,
    get_paynow_payment,
    get_paynow_payment_by_paynow_id,
    get_subscriber_for_user,
    get_user_by_id,
    insert_paynow_payment,
    list_parcel_reports,
    list_paynow_payments_for_user,
    list_invoices_for_user,
    mark_invoice_hook_called,
    mark_paynow_payment_created,
    mark_paynow_payment_error,
    refresh_user_billing_status,
    save_parcel_report,
    update_paynow_payment_status,
)
from app.email_service import send_payment_confirmation_email
from app.invoicing import on_payment_completed, public_invoice
from app.parcel_pdf import build_parcel_pdf
from app.surroundings import refresh_surroundings
from app.paynow_service import (
    PAYMENT_STATUSES,
    PaynowError,
    create_payment,
    get_payment_status,
)
from app.plans import (
    PERIOD_MONTH_DAYS,
    PRICE_INWESTOR_MONTH,
    PRICE_INWESTOR_PROMO,
    PRICE_REPORT_PDF,
    PRODUCT_INWESTOR_MONTH,
    PRODUCT_INWESTOR_PROMO,
    PRODUCT_REPORT_PDF,
    catalog_payload,
    entitlements,
    plan_status,
    product_by_code,
)
from app.trial import trial_status

log = logging.getLogger(__name__)


class BillingError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def public_billing_config() -> dict:
    catalog = catalog_payload()
    return {
        "paynow_enabled": paynow_enabled(),
        "paynow_env": paynow_env(),
        "currency": "PLN",
        "prices_are_gross": True,
        "first_month_price_pln": PRICE_INWESTOR_PROMO,
        "regular_price_pln": PRICE_INWESTOR_MONTH,
        "inwestor_promo_price_pln": PRICE_INWESTOR_PROMO,
        "inwestor_month_price_pln": PRICE_INWESTOR_MONTH,
        "report_pdf_price_pln": PRICE_REPORT_PDF,
        "period_days": PERIOD_MONTH_DAYS,
        "products": catalog["products"],
        "plans": catalog["items"],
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
    status = plan_status(subscriber) if subscriber else None
    payload.update(
        {
            "billing_status": live_billing_status(refreshed, trial_active=trial_active),
            "paid_until": _iso(paid_until),
            "eligible_for_first_month_promo": eligible_for_promo(refreshed, subscriber),
            "eligible_for_inwestor_promo": eligible_for_promo(refreshed, subscriber),
            "plan": status,
            "entitlements": entitlements(subscriber) if subscriber else entitlements(None),
            "payments": [_public_payment(item) for item in list_paynow_payments_for_user(user["id"])],
            "reports": list_parcel_reports(user["id"]),
            "invoices": [public_invoice(item) for item in list_invoices_for_user(user["id"])],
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
    if user.get("inwestor_promo_used") or user.get("has_used_first_month_promo"):
        return False
    if subscriber and (subscriber.get("inwestor_promo_used") or subscriber.get("promo_used")):
        return False
    return True


def start_checkout(user: dict, payload: dict | None = None) -> dict:
    if not paynow_enabled():
        raise BillingError("Płatności online Paynow są w trakcie aktywacji.", status_code=503)
    body = payload or {}
    subscriber = get_subscriber_for_user(user)
    product_code = (body.get("product_code") or "").strip().lower()
    if not product_code:
        product_code = PRODUCT_INWESTOR_PROMO if eligible_for_promo(user, subscriber) else PRODUCT_INWESTOR_MONTH
    product = product_by_code(product_code)
    if product is None:
        raise BillingError("Nieznany produkt.")
    if product.get("promo") and not eligible_for_promo(user, subscriber):
        raise BillingError("Promocyjne pierwsze 30 dni planu Inwestor za 49 zł zostało już wykorzystane.")
    teryt = (body.get("teryt") or "").strip() or None
    if product["kind"] == "report":
        if not teryt:
            raise BillingError("Do raportu PDF potrzebny jest identyfikator działki.")
        report = get_parcel(teryt)
        if report is None:
            raise BillingError("Najpierw trzeba prześwietlić działkę, potem można kupić raport PDF.")
        report = refresh_surroundings(report)
        ents = entitlements(subscriber) if subscriber else entitlements(None)
        if ents.get("pdf_reports_unlimited"):
            raise BillingError("Plan Pro zawiera raporty PDF bez dodatkowej opłaty.")
    invoice = _clean_invoice(body.get("invoice"), user)
    amount_grosze = int(product["price_pln"]) * 100
    description = f"Radar Gruntów: {product['name']}"
    external_id = str(uuid.uuid4())
    insert_paynow_payment(
        external_id=external_id,
        user_id=user["id"],
        amount_grosze=amount_grosze,
        is_first_month_promo=bool(product.get("promo")),
        status="NEW",
        product_code=product["code"],
        period_days=int(product.get("period_days") or 0),
        teryt=teryt,
        invoice=invoice,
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
        "product_code": product["code"],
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
    reports = [
        item for item in list_parcel_reports(user["id"]) if item.get("payment_external_id") == payment["external_id"]
    ]
    return {
        "order_id": payment["external_id"],
        "status": payment["status"],
        "amount_pln": payment["amount_pln"],
        "product_code": payment.get("product_code"),
        "paid_until": _iso(user_row.get("paid_until")),
        "billing_status": user_row.get("billing_status"),
        "report": reports[0] if reports else None,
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
        credited = credit_confirmed_paynow_payment(external_id, PERIOD_MONTH_DAYS)
        if credited and credited.get("credited") and credited.get("user"):
            user = credited["user"]
            payment = credited["payment"]
            if (payment.get("product_code") or "") == PRODUCT_REPORT_PDF or credited.get("kind") == "report":
                _fulfill_report(user, credited)
            try:
                send_payment_confirmation_email(
                    user["email"],
                    amount_pln=payment["amount_pln"],
                    paid_until=user.get("paid_until"),
                    product_code=payment.get("product_code"),
                )
            except Exception:
                log.warning("Potwierdzenie płatności nie zostało wysłane.")
            _invoke_invoice_hook(payment, user)
        return credited
    return {"credited": False, "payment": updated}


def fulfill_included_report(user: dict, subscriber: dict | None, teryt: str) -> dict:
    report = get_parcel(teryt)
    if report is None:
        raise BillingError("Najpierw trzeba prześwietlić działkę, potem można pobrać raport PDF.", status_code=404)
    report = refresh_surroundings(report)
    pdf = build_parcel_pdf(report)
    saved = save_parcel_report(
        user_id=user["id"],
        subscriber_id=None if not subscriber else subscriber.get("id"),
        teryt=teryt,
        pdf=pdf,
    )
    return saved


def _fulfill_report(user: dict, credited: dict) -> None:
    payment = credited["payment"]
    teryt = payment.get("teryt")
    if not teryt:
        log.warning("Płatność raportu %s nie ma TERYT.", payment.get("external_id"))
        return
    report = get_parcel(teryt)
    if report is None:
        log.warning("Brak prześwietlenia działki %s przy płatności raportu.", teryt)
        return
    report = refresh_surroundings(report)
    try:
        pdf = build_parcel_pdf(report)
        save_parcel_report(
            user_id=user["id"],
            subscriber_id=credited.get("subscriber_id"),
            teryt=teryt,
            pdf=pdf,
            payment_external_id=payment["external_id"],
        )
    except Exception:
        log.exception("Raport PDF nie został zapisany dla płatności %s.", payment.get("external_id"))


def _invoke_invoice_hook(payment: dict, user: dict) -> None:
    if not mark_invoice_hook_called(payment["external_id"]):
        return
    buyer = {
        "email": payment.get("invoice_email") or user.get("email"),
        "name": payment.get("invoice_name"),
        "address": payment.get("invoice_address"),
        "company": bool(payment.get("invoice_company")),
        "nip": payment.get("invoice_nip"),
        "company_name": payment.get("invoice_company_name"),
    }
    payload = {
        "external_id": payment["external_id"],
        "user_id": user["id"],
        "email": user.get("email"),
        "product_code": payment.get("product_code"),
        "amount_brutto_pln": payment.get("amount_pln"),
        "amount_grosze": payment.get("amount_grosze"),
        "period_days": payment.get("period_days") or 0,
        "period_start": payment.get("credited_at"),
        "period_end": _iso(user.get("paid_until")),
        "teryt": payment.get("teryt"),
        "buyer": buyer,
    }
    try:
        on_payment_completed(payload)
    except Exception:
        log.exception("Hak faktury nie powiódł się dla płatności %s.", payment.get("external_id"))


def _clean_invoice(raw: dict | None, user: dict) -> dict:
    payload = raw or {}
    company = bool(payload.get("company") or payload.get("faktura_na_firme"))
    address = (payload.get("address") or payload.get("adres") or "").strip()
    email = (payload.get("email") or user.get("email") or "").strip()
    name = (payload.get("name") or payload.get("imie_nazwisko") or "").strip()
    nip = "".join(ch for ch in str(payload.get("nip") or "") if ch.isdigit())
    company_name = (payload.get("company_name") or payload.get("nazwa_firmy") or "").strip()
    if not payload:
        return {
            "company": False,
            "nip": None,
            "company_name": None,
            "name": None,
            "address": None,
            "email": email,
        }
    if company:
        if len(nip) != 10:
            raise BillingError("Faktura na firmę wymaga poprawnego NIP.")
        if not company_name:
            raise BillingError("Faktura na firmę wymaga nazwy firmy.")
        if not address:
            raise BillingError("Faktura na firmę wymaga adresu.")
    else:
        if not name:
            raise BillingError("Do faktury dla osoby prywatnej potrzebne jest imię i nazwisko.")
        if not address:
            raise BillingError("Do faktury dla osoby prywatnej potrzebny jest adres.")
    return {
        "company": company,
        "nip": nip or None,
        "company_name": company_name or None,
        "name": name or None,
        "address": address,
        "email": email,
    }


def _public_payment(item: dict) -> dict:
    return {
        "order_id": item["external_id"],
        "date": item.get("created_at"),
        "amount_pln": item["amount_pln"],
        "amount_grosze": item["amount_grosze"],
        "status": item["status"],
        "is_first_month_promo": item["is_first_month_promo"],
        "product_code": item.get("product_code"),
        "teryt": item.get("teryt"),
    }


def _iso(value) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)
