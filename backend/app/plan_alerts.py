"""Treść alertu o zmianie planu. Wysyłka Telegram i e-mail, raz na zdarzenie."""

from __future__ import annotations

import html
import logging

from app.config import public_base_url
from app.email_service import send_email
from app.notify import deliver
from app.plan_classify import event_type_label, plan_kind_label
from app.plan_store import (
    alert_subscribers_for_event,
    claim_alert,
    impacts_for_events,
    mark_alert_sent,
    parcel_watches_for_gmina,
    release_alert,
)
from app.telegram import telegram_configured

log = logging.getLogger(__name__)


def alert_message(event: dict, impacts: list[dict] | None = None) -> str:
    gmina = event.get("commune") or event.get("gmina_teryt") or "gmina"
    lines = [
        "Zmiana planu · Ar — Radar gruntów",
        "",
        f"Gmina: {gmina}",
        f"Rodzaj: {plan_kind_label(event.get('plan_kind'))} — {event_type_label(event.get('event_type'))}",
        f"Tytuł: {event.get('title') or 'zdarzenie planistyczne'}",
    ]
    if event.get("deadline"):
        lines.append(f"Termin uwag / wniosków: {event['deadline']}")
    if event.get("source_url"):
        lines.append(f"Źródło: {event['source_url']}")
    watched = impacts or []
    changed = [item for item in watched if item.get("przeznaczenie_changed")]
    if changed:
        lines.append("")
        lines.append("Zmiana przeznaczenia na obserwowanych działkach:")
        for item in changed:
            lines.append(
                f"- {item.get('teryt')}: {item.get('old_zone') or 'brak danych'} → {item.get('new_zone') or 'brak danych'}"
            )
    elif watched:
        lines.append("")
        lines.append("Obserwowane działki w tej gminie:")
        for item in watched:
            label = item.get("summary") or "porównanie stref bez rozstrzygnięcia"
            lines.append(f"- {item.get('teryt')}: {label}")
    lines.extend(
        [
            "",
            "To jest informacja z publicznych rejestrów i BIP, nie przesądzenie o uchwaleniu planu.",
            f"Oś czasu: {public_base_url()}/",
        ]
    )
    return "\n".join(lines)


def alert_email_html(event: dict, impacts: list[dict] | None = None) -> str:
    text = alert_message(event, impacts)
    body = "<br>".join(html.escape(line) if line else "<br>" for line in text.splitlines())
    return f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      <p style="color:#0D5C5C;font-weight:700;margin:0 0 12px">Ar — Radar gruntów</p>
      <h1 style="font-size:20px;margin:0 0 12px">Zmiana planu miejscowego albo planu ogólnego</h1>
      <p>{body}</p>
    </div>
    """


def dispatch_event_alerts(event: dict) -> int:
    if event.get("baseline"):
        return 0
    impacts = impacts_for_events([event["id"]]).get(event["id"], [])
    watches = parcel_watches_for_gmina(event["gmina_teryt"])
    watched_parcels = {item["teryt"] for item in watches}
    relevant = [item for item in impacts if item.get("teryt") in watched_parcels] if watched_parcels else impacts
    sent = 0
    for subscriber in alert_subscribers_for_event(event):
        claim_id = claim_alert(subscriber["id"], event["id"])
        if claim_id is None:
            continue
        text = alert_message(event, relevant)
        telegram_ok = False
        email_ok = False
        message_id = None
        if telegram_configured() and subscriber.get("telegram_chat_id"):
            try:
                message_id = deliver(subscriber["telegram_chat_id"], text)
                telegram_ok = True
            except Exception:
                log.warning("Nie wysłano alertu planu na Telegram dla zdarzenia %s.", event.get("id"))
        if subscriber.get("email"):
            result = send_email(
                to=subscriber["email"],
                subject=f"Zmiana planu — {event.get('commune') or event.get('gmina_teryt')}",
                html=alert_email_html(event, relevant),
                text=text,
            )
            email_ok = bool(result.get("sent"))
        if telegram_ok or email_ok:
            mark_alert_sent(claim_id, telegram_message_id=message_id, telegram=telegram_ok, email=email_ok)
            sent += 1
        else:
            release_alert(claim_id)
    return sent
