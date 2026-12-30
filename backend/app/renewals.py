"""Przypomnienia przed końcem opłaconego okresu. Płatność nie odnawia się sama."""

from __future__ import annotations

import logging
import os
import threading
import time

from app.config import public_base_url
from app.db import list_renewal_candidates, mark_renewal_reminded
from app.email_service import send_renewal_reminder_email
from app.notify import deliver
from app.plans import plan_status
from app.telegram import telegram_configured

log = logging.getLogger(__name__)

REMIND_WITHIN_DAYS = 3
_LOOP_SECONDS = 6 * 3600


def start_renewal_reminders() -> None:
    if os.environ.get("RENEWAL_REMINDERS", "1") == "0":
        return
    thread = threading.Thread(target=_background_loop, name="renewal-reminders", daemon=True)
    thread.start()


def send_due_renewal_reminders() -> int:
    sent = 0
    for subscriber in list_renewal_candidates(REMIND_WITHIN_DAYS):
        status = plan_status(subscriber)
        if not status.get("paid_active"):
            continue
        link = f"{public_base_url()}/?cennik=1"
        label = status.get("next_charge_label") or "kolejny okres"
        emailed = False
        telegrammed = False
        if subscriber.get("email"):
            try:
                result = send_renewal_reminder_email(
                    subscriber["email"],
                    plan_name=status.get("plan_name") or "abonament",
                    ends_at=status.get("ends_at"),
                    pay_label=label,
                    pay_url=link,
                )
                emailed = bool(result.get("sent") or result.get("skipped"))
            except Exception:
                log.warning("Przypomnienie e-mail nie wyszło dla zapisu %s.", subscriber.get("id"))
        chat_id = subscriber.get("telegram_chat_id")
        if chat_id and telegram_configured():
            try:
                deliver(
                    int(chat_id),
                    (
                        f"Opłacony okres ({status.get('plan_name')}) kończy się wkrótce. "
                        f"Kolejny okres nie odnawia się automatycznie. "
                        f"Płatność: {link}"
                    ),
                )
                telegrammed = True
            except Exception:
                log.warning("Przypomnienie Telegram nie wyszło dla zapisu %s.", subscriber.get("id"))
        if emailed or telegrammed or not subscriber.get("email"):
            mark_renewal_reminded(int(subscriber["id"]))
            sent += 1
    return sent


def _background_loop() -> None:
    while True:
        try:
            send_due_renewal_reminders()
        except Exception:
            log.warning("Przypomnienia o końcu okresu nie zostały wysłane.")
        time.sleep(_LOOP_SECONDS)
