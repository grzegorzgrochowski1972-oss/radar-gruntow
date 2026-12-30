"""Alert o nowym ogłoszeniu z rynku: Telegram i e-mail, raz na ogłoszenie i abonenta."""

from __future__ import annotations

import logging

from app.config import public_base_url
from app.db import (
    claim_market_alert,
    list_market_alert_candidates,
    mark_market_alert_sent,
    release_market_alert,
)
from app.email_service import send_market_listing_email
from app.market import apply_user_threshold, listing_matches_watch
from app.notify import deliver
from app.plans import entitlements, plan_status
from app.telegram import telegram_configured
from app.valuation import meets_discount_threshold

log = logging.getLogger(__name__)


def notify_new_market_listings(listings: list[dict]) -> int:
    if not listings:
        return 0
    sent = 0
    candidates = list_market_alert_candidates()
    for listing in listings:
        if not listing.get("is_canonical", True):
            continue
        if listing.get("sanity_ok") is False:
            continue
        if not listing.get("comparable") or listing.get("discount_pct") is None:
            continue
        for subscriber in candidates:
            if not subscriber.get("auto_alerts", True):
                continue
            if not entitlements(subscriber).get("alerts_market"):
                continue
            threshold = subscriber.get("discount_threshold_pct")
            if threshold is None or not meets_discount_threshold(listing.get("discount_pct"), threshold):
                continue
            watch = subscriber.get("watch") or {}
            if not listing_matches_watch(listing, watch, subscriber):
                continue
            canonical_id = int(listing.get("canonical_id") or listing["id"])
            claim_id = claim_market_alert(subscriber["id"], int(listing["id"]), canonical_id)
            if claim_id is None:
                continue
            view = apply_user_threshold(listing, float(threshold))
            telegram_ok = False
            email_ok = False
            if subscriber.get("telegram_chat_id") and telegram_configured():
                try:
                    deliver(int(subscriber["telegram_chat_id"]), market_telegram_message(view))
                    telegram_ok = True
                except Exception:
                    log.warning("Nie wysłano alertu Telegram o ogłoszeniu z rynku.")
            if subscriber.get("email"):
                try:
                    result = send_market_listing_email(subscriber["email"], view)
                    email_ok = bool(result.get("sent"))
                except Exception:
                    log.warning("Nie wysłano alertu e-mail o ogłoszeniu z rynku.")
            if telegram_ok or email_ok:
                mark_market_alert_sent(claim_id, telegram_sent=telegram_ok, email_sent=email_ok)
                sent += 1
            else:
                # Brak kanału albo obie wysyłki padły: rezerwacja schodzi, żeby kolejny skan mógł spróbować,
                # ale tylko gdy był skonfigurowany choć jeden kanał. Gdy nie ma ani Telegrama, ani poczty,
                # zostawiamy wpis, żeby nie kręcić pustych prób przy każdym skanie.
                if telegram_configured() or subscriber.get("email"):
                    if subscriber.get("telegram_chat_id") or subscriber.get("email"):
                        release_market_alert(claim_id)
                    else:
                        mark_market_alert_sent(claim_id, telegram_sent=False, email_sent=False)
                else:
                    mark_market_alert_sent(claim_id, telegram_sent=False, email_sent=False)
    return sent


def market_telegram_message(item: dict) -> str:
    base = public_base_url()
    listing_link = f"{base}/?ogloszenie={item['id']}"
    lines = [
        "Nowe ogłoszenie z rynku · Ar — Radar gruntów",
        "",
        item.get("title") or "Ogłoszenie działki",
        f"Cena: {_amount(item.get('price_pln'))} zł",
    ]
    if item.get("price_per_m2") is not None:
        lines.append(f"Stawka: {_amount(item.get('price_per_m2'))} zł/m²")
    if item.get("area_m2") is not None:
        lines.append(f"Powierzchnia: {_amount(item.get('area_m2'))} m²")
    if item.get("rcn_median_per_m2") is not None:
        lines.append(f"Mediana RCN: {_amount(item.get('rcn_median_per_m2'))} zł/m²")
    if item.get("discount_pct") is not None:
        lines.append(f"Rabat względem mediany RCN: {_amount(item.get('discount_pct'))}%")
    place = item.get("location_text") or item.get("gmina")
    if place:
        lines.append(f"Lokalizacja: {place}")
    lines.extend(
        [
            "",
            f"Źródło: {item.get('source_url')}",
            f"Karta w serwisie: {listing_link}",
        ]
    )
    if item.get("teryt"):
        lines.append(f"Działka: {base}/?teryt={item['teryt']}")
    lines.extend(
        [
            "",
            "To jest orientacja z Rejestru Cen Nieruchomości, a nie operat szacunkowy.",
        ]
    )
    if item.get("attribution"):
        lines.append(f"Dane katalogu: {item['attribution']}.")
    return "\n".join(lines)


def _amount(value) -> str:
    if value is None:
        return "brak"
    number = float(value)
    if abs(number - round(number)) < 0.001:
        return f"{int(round(number)):,}".replace(",", " ")
    text = f"{number:,.2f}".replace(",", " ").replace(".", ",")
    return text
