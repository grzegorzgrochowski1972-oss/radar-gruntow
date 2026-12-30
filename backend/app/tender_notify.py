"""Alert o okazji z przetargu: Telegram i e-mail, raz na ogłoszenie i abonenta.

Po każdym odświeżeniu listy wychodzą też okazje, które już były na liście.
Tabela tender_alert_deliveries pilnuje, żeby ta sama pozycja nie poszła drugi raz.
Pozycje ze strażnikiem „wymaga sprawdzenia” są pomijane.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import quote

from app.config import public_base_url
from app.db import (
    claim_tender_alert,
    list_market_alert_candidates,
    mark_tender_alert_sent,
    release_tender_alert,
)
from app.email_service import send_tender_opportunity_email
from app.market import listing_matches_watch
from app.notify import deliver
from app.plans import alerts_allowed
from app.telegram import telegram_configured
from app.valuation import OPPORTUNITY_DISCOUNT_PCT, meets_discount_threshold

log = logging.getLogger(__name__)

SANITY_MARK = "wymaga sprawdzenia"


def notify_tender_opportunities(items: list[dict]) -> int:
    if not items:
        return 0
    sent = 0
    try:
        candidates = list_market_alert_candidates()
    except Exception as exc:
        log.warning("Nie odczytano abonentów do alertów o przetargach: %s", exc)
        return 0
    for item in items:
        if tender_needs_check(item):
            continue
        if item.get("discount_pct") is None:
            continue
        for subscriber in candidates:
            if not subscriber.get("auto_alerts", True):
                continue
            if subscriber.get("tender_alerts", True) is False:
                continue
            if not alerts_allowed(subscriber):
                continue
            if not subscriber.get("telegram_chat_id") and not subscriber.get("email"):
                continue
            threshold = subscriber.get("discount_threshold_pct")
            if threshold is None:
                threshold = OPPORTUNITY_DISCOUNT_PCT
            if not meets_discount_threshold(item.get("discount_pct"), threshold):
                continue
            watch = subscriber.get("watch") or {}
            if not listing_matches_watch(tender_as_listing(item), watch, subscriber):
                continue
            key = tender_alert_key(item)
            if not key:
                continue
            try:
                claim_id = claim_tender_alert(subscriber["id"], key)
            except Exception as exc:
                log.warning("Nie zarezerwowano alertu o przetargu: %s", exc)
                continue
            if claim_id is None:
                continue
            view = dict(item)
            view["opportunity_threshold_pct"] = float(threshold)
            telegram_ok = False
            email_ok = False
            if subscriber.get("telegram_chat_id") and telegram_configured():
                try:
                    deliver(int(subscriber["telegram_chat_id"]), tender_telegram_message(view))
                    telegram_ok = True
                except Exception:
                    log.warning("Nie wysłano alertu Telegram o okazji z przetargu.")
            if subscriber.get("email"):
                try:
                    result = send_tender_opportunity_email(subscriber["email"], view)
                    email_ok = bool(result.get("sent"))
                except Exception:
                    log.warning("Nie wysłano alertu e-mail o okazji z przetargu.")
            if telegram_ok or email_ok:
                mark_tender_alert_sent(claim_id, telegram=telegram_ok, email=email_ok)
                sent += 1
            else:
                if telegram_configured() or subscriber.get("email"):
                    if subscriber.get("telegram_chat_id") or subscriber.get("email"):
                        release_tender_alert(claim_id)
                    else:
                        mark_tender_alert_sent(claim_id, telegram=False, email=False)
                else:
                    mark_tender_alert_sent(claim_id, telegram=False, email=False)
    return sent


def tender_needs_check(item: dict) -> bool:
    note = str(item.get("rcn_note") or "")
    return SANITY_MARK in note.lower()


def tender_alert_key(item: dict) -> str:
    url = (item.get("url") or "").split("#")[0].rstrip("/")
    title = re.sub(r"\s+", " ", (item.get("title") or "").strip().lower())
    teryt = (item.get("teryt") or "").strip()
    deadline = str(item.get("deadline") or "")[:10]
    if not url and not title:
        return ""
    return f"{url}|{title}|{teryt}|{deadline}"


def tender_as_listing(item: dict) -> dict:
    parcels = item.get("parcel_numbers") or []
    parcel_text = " ".join(str(part) for part in parcels if part)
    location = " ".join(
        str(part)
        for part in (
            item.get("location_text"),
            item.get("gmina"),
            item.get("obreb"),
            item.get("powiat") or item.get("county"),
            parcel_text,
        )
        if part
    )
    return {
        "gmina": item.get("gmina"),
        "powiat": item.get("powiat") or item.get("county"),
        "wojewodztwo": item.get("wojewodztwo"),
        "location_text": location or item.get("location_text"),
        "title": item.get("title"),
        "teryt": item.get("teryt"),
        "price_pln": item.get("price_total"),
        "area_m2": item.get("area_m2"),
    }


def parcel_card_url(item: dict) -> str | None:
    teryt = (item.get("teryt") or "").strip()
    if not teryt:
        return None
    return f"{public_base_url()}/?teryt={quote(teryt, safe='')}"


def tender_place_line(item: dict) -> str:
    bits = []
    if item.get("gmina"):
        bits.append(str(item["gmina"]))
    if item.get("obreb"):
        bits.append(f"obręb {item['obreb']}")
    parcels = item.get("parcel_numbers") or []
    if parcels:
        bits.append("działka " + ", ".join(str(part) for part in parcels if part))
    elif item.get("teryt"):
        bits.append(str(item["teryt"]))
    return ", ".join(bits) if bits else "brak w ogłoszeniu"


def tender_telegram_message(item: dict) -> str:
    lines = [
        "Okazja z przetargu · Ar — Radar gruntów",
        "",
        item.get("title") or "Ogłoszenie sprzedaży gruntu",
        f"Gmina / obręb / działka: {tender_place_line(item)}",
        f"Cena wywoławcza: {_amount(item.get('price_total'))} zł",
        f"Powierzchnia: {_amount(item.get('area_m2'))} m²",
        f"Stawka: {_amount(item.get('price_per_m2'))} zł/m²",
        f"Mediana RCN: {_amount(item.get('rcn_median_per_m2'))} zł/m²",
        f"Liczba transakcji RCN: {_amount(item.get('rcn_transactions'))}",
        f"Rabat względem mediany RCN: {_amount(item.get('discount_pct'))}%",
        f"Termin przetargu: {item.get('deadline') or 'brak w ogłoszeniu'}",
        "",
        f"Źródło: {item.get('url') or 'brak'}",
    ]
    card = parcel_card_url(item)
    if card:
        lines.append(f"Karta działki: {card}")
    else:
        lines.append(f"Lista przetargów: {public_base_url()}/")
    lines.extend(
        [
            "",
            "To jest orientacja z Rejestru Cen Nieruchomości, a nie operat szacunkowy.",
            "W przetargu cena wywoławcza może wzrosnąć.",
        ]
    )
    return "\n".join(lines)


def _amount(value) -> str:
    if value is None:
        return "brak"
    number = float(value)
    if abs(number - round(number)) < 0.001:
        return f"{int(round(number)):,}".replace(",", " ")
    text = f"{number:,.2f}".replace(",", " ").replace(".", ",")
    return text
