"""Hak fakturowania po potwierdzonej płatności.

Osobny PR podepnie Fakturownię. Ta funkcja jest wywoływana raz na płatność,
po zaksięgowaniu webhooka Paynow. Ponowione wywołanie z tym samym
external_id nie powinno wystawiać drugiej faktury — wywołujący gwarantuje
idempotencję przez credited_at / invoiced_at.
"""

from __future__ import annotations

import logging
from typing import Any, TypedDict

log = logging.getLogger(__name__)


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
    """No-op. Fakturownia zostanie podpięta w osobnym PR.

    Wywołanie jest idempotentne po stronie billingu: hak dostaje jedną
    potwierdzoną płatność. Implementacja faktur powinna i tak sprawdzać
    external_id, zanim wystawi dokument.
    """
    log.info(
        "Płatność %s (%s, %s zł brutto) oczekuje na fakturę — hak Fakturowni nie jest jeszcze podpięty.",
        payment.get("external_id"),
        payment.get("product_code"),
        payment.get("amount_brutto_pln"),
    )
    return None
