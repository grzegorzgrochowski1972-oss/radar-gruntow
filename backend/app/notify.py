"""Wysyłka okazji na Telegram w chwili zapisu ceny ofertowej.

Nie ma osobnego harmonogramu. Wiadomość wychodzi tylko wtedy, gdy naraz:
cena jest co najmniej o próg abonenta poniżej mediany RCN, działka pasuje
do zapisanego obszaru (pusty obszar nikogo nie wyklucza), abonament jest aktywny
(trial, pierwszy miesiąc 199 zł albo plan regularny 299 zł),
Telegram jest powiązany, a działka przechodzi sprawdzalne warunki flipu
(dojazd, brak gleby I–III, brak strefy zalewowej, brak Natura 2000 oraz
sensowny podział, jeśli symulator go policzył). Bez tokena bota nic nie wychodzi.
Ta sama cena tej samej działki nie idzie do tego samego abonenta drugi raz.
"""

from __future__ import annotations

import logging
from decimal import Decimal, ROUND_HALF_UP

from app.db import (
    claim_opportunity,
    list_notification_candidates,
    mark_opportunity_sent,
    release_opportunity,
)
from app.flip import flip_gate_reason, subscriber_area_matches
from app.telegram import TelegramClient, TelegramError, bot_token, opportunity_message, telegram_configured
from app.valuation import meets_discount_threshold

log = logging.getLogger(__name__)


def notify_saved_asking_price(teryt: str, comparison: dict, report: dict | None = None) -> int:
    if not comparison.get("comparable"):
        return 0
    discount = comparison.get("discount_pct")
    if discount is None:
        return 0
    if not telegram_configured():
        return 0
    price = _price_key(comparison.get("asking_price_pln"))
    if price is None or price <= 0:
        return 0
    parcel = report or {}
    if flip_gate_reason(parcel):
        return 0
    sent = 0
    for subscriber in list_notification_candidates():
        threshold = subscriber["discount_threshold_pct"]
        if threshold is None or not meets_discount_threshold(discount, threshold):
            continue
        if not subscriber_area_matches(subscriber.get("area_label"), parcel):
            continue
        claim_id = claim_opportunity(
            subscriber["id"],
            teryt,
            price,
            discount,
            threshold,
        )
        if claim_id is None:
            continue
        text = opportunity_message(
            teryt=teryt,
            asking_price_pln=float(price),
            discount_pct=float(discount),
            asking_per_m2=comparison.get("asking_per_m2"),
            median_per_m2=comparison.get("rcn_median_per_m2"),
        )
        try:
            message_id = deliver(subscriber["telegram_chat_id"], text)
        except Exception:
            log.warning("Nie wysłano powiadomienia o okazji dla działki %s.", teryt)
            release_opportunity(claim_id)
            continue
        mark_opportunity_sent(claim_id, message_id)
        sent += 1
    return sent


def deliver(chat_id: int, text: str) -> int | None:
    token = bot_token()
    if not token:
        raise TelegramError("Telegram nie jest podłączony.")
    client = TelegramClient(token)
    try:
        result = client.send_message(int(chat_id), text)
    finally:
        client.close()
    if isinstance(result, dict) and result.get("message_id") is not None:
        return int(result["message_id"])
    return None


def _price_key(value) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except Exception:
        return None
