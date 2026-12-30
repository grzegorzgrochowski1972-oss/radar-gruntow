"""Faktury VAT w Fakturowni po potwierdzonej płatności Paynow.

Hak `on_payment_completed` jest wołany raz na płatność. Wystawienie i tak
sprawdza `external_id`, więc ponowiony webhook nie tworzy drugiego dokumentu.
Brak zmiennych Fakturowni pomija fakturę i nie przerywa płatności.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import date, datetime, timezone
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from app.config import fakturownia_enabled, invoice_seller, split_pl_address
from app.db import (
    enqueue_invoice,
    get_invoice_by_payment,
    get_paynow_payment,
    get_user_by_id,
    list_invoices_to_retry,
    mark_invoice_email,
    mark_invoice_failed,
    mark_invoice_issued,
    mark_invoice_skipped,
)
from app.email_service import send_invoice_email
from app.fakturownia import (
    FakturowniaError,
    create_invoice,
    find_invoice_by_oid,
    public_invoice_urls,
    send_invoice_by_email,
)
from app.plans import product_by_code

log = logging.getLogger(__name__)

WARSAW = ZoneInfo("Europe/Warsaw")
VAT_TAX = 23
_LOOP_SECONDS = 120
_RETRY_STARTED = False


class InvoiceBuyer(TypedDict, total=False):
    email: str
    name: str | None
    address: str | None
    company: bool
    nip: str | None
    company_name: str | None


class CompletedPayment(TypedDict, total=False):
    """Dane przekazywane do wystawienia faktury.

    Pola:
    - external_id: nasze zamówienie
    - user_id, email
    - product_code: np. inwestor_month, report_pdf
    - amount_brutto_pln / amount_grosze
    - period_days, period_start, period_end
    - teryt: tylko przy raporcie PDF
    - buyer: dane do faktury (firma albo osoba prywatna)
    """

    external_id: str
    user_id: int
    email: str
    product_code: str
    amount_brutto_pln: int
    amount_grosze: int
    period_days: int
    period_start: str | None
    period_end: str | None
    teryt: str | None
    buyer: InvoiceBuyer


def on_payment_completed(payment: dict[str, Any]) -> None:
    """Kolejkuje fakturę i próbuje ją wystawić. Błąd nie wraca do płatności."""
    external_id = str(payment.get("external_id") or "").strip()
    if not external_id or payment.get("user_id") is None:
        log.warning("Hak faktury bez identyfikatora płatności albo konta.")
        return None
    try:
        _enqueue_from_payment(payment)
        if os.environ.get("INVOICE_BACKGROUND", "1") == "0":
            process_invoice(external_id, payment=payment)
        else:
            thread = threading.Thread(
                target=_process_safely,
                args=(external_id, payment),
                name=f"invoice-{external_id[:8]}",
                daemon=True,
            )
            thread.start()
    except Exception:
        log.exception("Faktura dla płatności %s nie została zakolejkowana.", external_id)
    return None


def start_invoice_retries() -> None:
    global _RETRY_STARTED
    if os.environ.get("INVOICE_RETRY_BACKGROUND", "1") == "0":
        return
    if _RETRY_STARTED:
        return
    _RETRY_STARTED = True
    thread = threading.Thread(target=_background_loop, name="invoice-retries", daemon=True)
    thread.start()


def retry_failed_invoices() -> int:
    processed = 0
    for item in list_invoices_to_retry():
        process_invoice(item["payment_external_id"])
        processed += 1
    return processed


def process_invoice(external_id: str, payment: dict[str, Any] | None = None) -> dict | None:
    """Wystawia fakturę, jeśli jeszcze jej nie ma, i wysyła ją nabywcy."""
    invoice = get_invoice_by_payment(external_id)
    payload = payment or _payment_from_store(external_id)
    if invoice is None:
        if payload is None:
            return None
        invoice = _enqueue_from_payment(payload)
    if payload is None:
        mark_invoice_failed(external_id, "missing_payment")
        return get_invoice_by_payment(external_id)

    if invoice.get("status") == "sent" and invoice.get("fakturownia_id"):
        return invoice

    if invoice.get("fakturownia_id"):
        _deliver_invoice(invoice, payload)
        return get_invoice_by_payment(external_id)

    if not fakturownia_enabled():
        log.warning(
            "Fakturownia nie jest skonfigurowana (FAKTUROWNIA_DOMAIN / FAKTUROWNIA_API_TOKEN). "
            "Faktura dla płatności %s zostanie wystawiona po uzupełnieniu zmiennych.",
            external_id,
        )
        mark_invoice_skipped(external_id, "missing_env")
        return get_invoice_by_payment(external_id)

    try:
        remote = find_invoice_by_oid(external_id)
        if remote is None:
            remote = create_invoice(build_invoice_payload(payload))
        stored = _store_remote_invoice(external_id, remote)
    except FakturowniaError:
        log.warning("Faktura dla płatności %s nie została wystawiona.", external_id)
        mark_invoice_failed(external_id, "api_error")
        return get_invoice_by_payment(external_id)
    except Exception:
        log.exception("Faktura dla płatności %s zakończyła się błędem.", external_id)
        mark_invoice_failed(external_id, "unexpected_error")
        return get_invoice_by_payment(external_id)

    _deliver_invoice(stored, payload)
    return get_invoice_by_payment(external_id)


def build_invoice_payload(payment: dict[str, Any]) -> dict[str, Any]:
    buyer = payment.get("buyer") or {}
    company = bool(buyer.get("company"))
    paid_on = _payment_date(payment)
    amount = _amount_brutto(payment)
    seller = invoice_seller()
    street, post_code, city = split_pl_address(str(buyer.get("address") or ""))
    invoice: dict[str, Any] = {
        "kind": "vat",
        "sell_date": paid_on,
        "issue_date": paid_on,
        "paid_date": paid_on,
        "payment_to": paid_on,
        "status": "paid",
        "paid": f"{amount:.2f}",
        "payment_type": "Paynow",
        "currency": "PLN",
        "lang": "pl",
        "oid": payment.get("external_id"),
        "oid_unique": "yes",
        "buyer_company": company,
        "buyer_email": (buyer.get("email") or payment.get("email") or "").strip(),
        "buyer_country": "PL",
        "seller_name": seller["name"],
        "seller_tax_no": seller["nip"],
        "seller_street": seller["street"],
        "seller_post_code": seller["post_code"],
        "seller_city": seller["city"],
        "seller_country": "PL",
        "positions": [
            {
                "name": position_name(payment),
                "quantity": 1,
                "tax": VAT_TAX,
                "price_gross": amount,
                "total_price_gross": amount,
            }
        ],
        "calculating_strategy": {
            "position": "keep_gross",
            "sum": "keep_gross",
            "invoice_form_price_kind": "gross",
        },
    }
    if seller.get("email"):
        invoice["seller_email"] = seller["email"]
    if company:
        invoice["buyer_name"] = (buyer.get("company_name") or buyer.get("name") or "").strip()
        invoice["buyer_tax_no"] = "".join(ch for ch in str(buyer.get("nip") or "") if ch.isdigit())
    else:
        invoice["buyer_name"] = (buyer.get("name") or payment.get("email") or "Nabywca").strip()
        invoice["buyer_tax_no_kind"] = "empty"
    if street:
        invoice["buyer_street"] = street
    elif buyer.get("address"):
        invoice["buyer_street"] = str(buyer.get("address")).strip()
    if post_code:
        invoice["buyer_post_code"] = post_code
    if city:
        invoice["buyer_city"] = city
    return invoice


def position_name(payment: dict[str, Any]) -> str:
    code = (payment.get("product_code") or "").strip()
    product = product_by_code(code) or {}
    if product.get("kind") == "report" or code == "report_pdf":
        teryt = (payment.get("teryt") or "").strip()
        if teryt:
            return f"Radar gruntów — raport PDF działki {teryt}"
        return "Radar gruntów — raport PDF działki"
    plan = {
        "start": "Start",
        "inwestor": "Inwestor",
        "pro": "Pro",
    }.get(str(product.get("plan_code") or ""), "abonament")
    days = int(payment.get("period_days") or product.get("period_days") or 0)
    if days >= 360:
        period = "rok"
    elif days:
        period = f"{days} dni"
    else:
        period = product.get("period_label") or "30 dni"
    return f"Radar gruntów — plan {plan}, {period}"


def public_invoice(item: dict) -> dict:
    issued = item.get("status") in {"issued", "sent"} and item.get("fakturownia_id")
    pdf_href = None
    if issued:
        pdf_href = f"/api/invoices/{item['payment_external_id']}/pdf"
    return {
        "order_id": item["payment_external_id"],
        "number": item.get("number"),
        "date": item.get("paid_on") or item.get("issued_at") or item.get("created_at"),
        "amount_pln": item.get("amount_pln"),
        "status": item.get("status"),
        "email_status": item.get("email_status"),
        "pdf_url": pdf_href,
        "view_url": item.get("view_url") if issued else None,
        "product_code": item.get("product_code"),
    }


def _enqueue_from_payment(payment: dict[str, Any]) -> dict:
    amount_grosze = payment.get("amount_grosze")
    if amount_grosze is None:
        amount_grosze = int(payment.get("amount_brutto_pln") or 0) * 100
    return enqueue_invoice(
        payment_external_id=str(payment["external_id"]),
        user_id=int(payment["user_id"]),
        amount_grosze=int(amount_grosze),
        product_code=payment.get("product_code"),
        paid_on=_payment_date(payment),
    )


def _store_remote_invoice(external_id: str, remote: dict[str, Any]) -> dict:
    token = str(remote.get("token") or "").strip() or None
    view_url, pdf_url = public_invoice_urls(token)
    stored = mark_invoice_issued(
        external_id,
        fakturownia_id=int(remote["id"]),
        number=str(remote.get("number") or "") or None,
        view_url=view_url,
        pdf_url=pdf_url,
        token=token,
    )
    if stored is None:
        raise FakturowniaError("Nie udało się zapisać faktury.")
    return stored


def _deliver_invoice(invoice: dict, payment: dict[str, Any]) -> None:
    if invoice.get("email_status") == "sent" or invoice.get("status") == "sent":
        return
    buyer = payment.get("buyer") or {}
    email = (buyer.get("email") or payment.get("email") or "").strip()
    invoice_id = invoice.get("fakturownia_id")
    sent = False
    channel = "failed"
    if invoice_id and fakturownia_enabled():
        try:
            send_invoice_by_email(int(invoice_id), email or None)
            sent = True
            channel = "fakturownia"
        except FakturowniaError:
            log.warning(
                "Fakturownia nie wysłała faktury %s e-mailem. Zostanie użyta poczta zapasowa.",
                invoice.get("number") or invoice_id,
            )
    if not sent and email:
        pdf_link = invoice.get("pdf_url") or invoice.get("view_url")
        result = send_invoice_email(
            email,
            number=invoice.get("number"),
            amount_pln=invoice.get("amount_pln") or _amount_brutto(payment),
            pdf_url=pdf_link,
        )
        if result.get("sent"):
            sent = True
            channel = "resend"
        elif result.get("skipped"):
            channel = "skipped"
    mark_invoice_email(invoice["payment_external_id"], channel, sent=sent)


def _payment_from_store(external_id: str) -> dict[str, Any] | None:
    payment = get_paynow_payment(external_id)
    if payment is None:
        return None
    user = get_user_by_id(payment["user_id"]) or {}
    return {
        "external_id": payment["external_id"],
        "user_id": payment["user_id"],
        "email": user.get("email"),
        "product_code": payment.get("product_code"),
        "amount_brutto_pln": payment.get("amount_pln"),
        "amount_grosze": payment.get("amount_grosze"),
        "period_days": payment.get("period_days") or 0,
        "period_start": payment.get("credited_at"),
        "period_end": None,
        "teryt": payment.get("teryt"),
        "buyer": {
            "email": payment.get("invoice_email") or user.get("email"),
            "name": payment.get("invoice_name"),
            "address": payment.get("invoice_address"),
            "company": bool(payment.get("invoice_company")),
            "nip": payment.get("invoice_nip"),
            "company_name": payment.get("invoice_company_name"),
        },
    }


def _payment_date(payment: dict[str, Any]) -> str:
    raw = payment.get("period_start") or payment.get("credited_at")
    parsed = _parse_datetime(raw) or datetime.now(timezone.utc)
    return parsed.astimezone(WARSAW).date().isoformat()


def _parse_datetime(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _amount_brutto(payment: dict[str, Any]) -> float:
    if payment.get("amount_grosze") is not None:
        return int(payment["amount_grosze"]) / 100
    return float(payment.get("amount_brutto_pln") or 0)


def _process_safely(external_id: str, payment: dict[str, Any]) -> None:
    try:
        process_invoice(external_id, payment=payment)
    except Exception:
        log.exception("Faktura dla płatności %s nie została wystawiona w tle.", external_id)


def _background_loop() -> None:
    while True:
        try:
            retry_failed_invoices()
        except Exception:
            log.warning("Ponowienie faktur nie powiodło się.")
        time.sleep(_LOOP_SECONDS)
