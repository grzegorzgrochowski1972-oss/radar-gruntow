"""Wysyłka maili transakcyjnych przez Resend. Brak klucza nie przerywa rejestracji."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import email_from, public_base_url, resend_api_key

log = logging.getLogger(__name__)

RESEND_URL = "https://api.resend.com/emails"
SEND_TIMEOUT = 15.0


def send_email(*, to: str, subject: str, html: str, text: str) -> dict[str, Any]:
    """Wysyła wiadomość albo zwraca wynik bez wyjątku, gdy poczta nie jest skonfigurowana."""
    api_key = resend_api_key()
    if not api_key:
        log.warning(
            "Wysyłka e-mail jest wyłączona: brak RESEND_API_KEY. "
            "Wiadomość „%s” nie została wysłana.",
            subject,
        )
        return {
            "ok": False,
            "sent": False,
            "skipped": True,
            "reason": "missing_api_key",
        }
    payload = {
        "from": email_from(),
        "to": [to],
        "subject": subject,
        "html": html,
        "text": text,
    }
    try:
        with httpx.Client(timeout=SEND_TIMEOUT) as client:
            response = client.post(
                RESEND_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        if response.status_code >= 400:
            log.warning("Dostawca poczty odrzucił wiadomość „%s” (HTTP %s).", subject, response.status_code)
            return {
                "ok": False,
                "sent": False,
                "skipped": False,
                "reason": "provider_error",
                "status_code": response.status_code,
            }
        body = {}
        try:
            body = response.json()
        except ValueError:
            body = {}
        return {
            "ok": True,
            "sent": True,
            "skipped": False,
            "id": body.get("id"),
        }
    except Exception:
        log.warning("Wiadomość „%s” nie została wysłana z powodu błędu połączenia.", subject)
        return {
            "ok": False,
            "sent": False,
            "skipped": False,
            "reason": "network_error",
        }


def send_welcome_email(to: str) -> dict[str, Any]:
    base = public_base_url()
    subject = "Konto w serwisie Ar — Radar gruntów zostało utworzone"
    text = (
        "Konto w serwisie Ar — Radar gruntów zostało utworzone.\n\n"
        "Uruchomiono 7-dniowy bezpłatny okres próbny (0 zł, bez podawania karty). "
        "W tym czasie dostępne są prześwietlenia działek i alerty Telegram.\n\n"
        f"Serwis: {base}/\n"
        "Po okresie próbnym pierwszy miesiąc kosztuje 199 zł, a kolejne 299 zł/mies. "
        "Z płatnego planu można zrezygnować w dowolnym momencie przed kolejnym okresem rozliczeniowym.\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      <p style="color:#0D5C5C;font-weight:700;margin:0 0 12px">Ar — Radar gruntów</p>
      <h1 style="font-size:20px;margin:0 0 12px">Konto zostało utworzone</h1>
      <p>Uruchomiono 7-dniowy bezpłatny okres próbny (0 zł, bez podawania karty).
      W tym czasie dostępne są prześwietlenia działek i alerty Telegram.</p>
      <p><a href="{base}/" style="color:#0D5C5C">Otwórz serwis</a></p>
      <p>Po okresie próbnym pierwszy miesiąc kosztuje 199 zł, a kolejne 299 zł/mies.
      Z płatnego planu można zrezygnować w dowolnym momencie przed kolejnym okresem rozliczeniowym.</p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)


def send_payment_confirmation_email(
    to: str,
    *,
    mode: str,
    paid_until=None,
    promo: bool = False,
) -> dict[str, Any]:
    base = public_base_url()
    until_label = _paid_until_label(paid_until)
    if mode == "subscription":
        access_line = "Uruchomiono subskrypcję kartą z automatycznym odnowieniem."
        price_line = (
            "Za pierwszy miesiąc pobrano 199 zł. Kolejne odnowienie: 299 zł/mies."
            if promo
            else "Pobrano 299 zł za miesiąc dostępu."
        )
    else:
        access_line = "Dostęp na 30 dni został przedłużony."
        price_line = (
            "Pobrano 199 zł za pierwszy okres 30 dni."
            if promo
            else "Pobrano 299 zł za 30 dni dostępu."
        )
    until_line = f" Dostęp jest ważny do {until_label}." if until_label else ""
    subject = "Płatność w serwisie Ar — Radar gruntów została potwierdzona"
    text = (
        "Płatność została potwierdzona.\n\n"
        f"{access_line}{until_line}\n"
        f"{price_line}\n\n"
        f"Serwis: {base}/\n"
        "Faktury i zarządzanie subskrypcją są dostępne w panelu konta po zalogowaniu.\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      <p style="color:#0D5C5C;font-weight:700;margin:0 0 12px">Ar — Radar gruntów</p>
      <h1 style="font-size:20px;margin:0 0 12px">Płatność została potwierdzona</h1>
      <p>{access_line}{until_line}</p>
      <p>{price_line}</p>
      <p><a href="{base}/" style="color:#0D5C5C">Otwórz serwis</a></p>
      <p>Faktury i zarządzanie subskrypcją są dostępne w panelu konta po zalogowaniu.</p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)


def _paid_until_label(paid_until) -> str:
    if paid_until is None:
        return ""
    if hasattr(paid_until, "strftime"):
        moment = paid_until
        try:
            from zoneinfo import ZoneInfo

            if getattr(moment, "tzinfo", None) is None:
                from datetime import timezone

                moment = moment.replace(tzinfo=timezone.utc)
            return moment.astimezone(ZoneInfo("Europe/Warsaw")).strftime("%d.%m.%Y")
        except Exception:
            return moment.strftime("%d.%m.%Y")
    return str(paid_until)


def send_password_reset_email(to: str, token: str) -> dict[str, Any]:
    base = public_base_url()
    link = f"{base}/?reset_token={token}"
    subject = "Link do zmiany hasła w serwisie Ar — Radar gruntów"
    text = (
        "Otrzymano prośbę o zmianę hasła w serwisie Ar — Radar gruntów.\n\n"
        f"Link do zmiany hasła (ważny 60 minut):\n{link}\n\n"
        "Jeśli ta prośba nie została złożona, wiadomość można zignorować. Hasło pozostanie bez zmian.\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      <p style="color:#0D5C5C;font-weight:700;margin:0 0 12px">Ar — Radar gruntów</p>
      <h1 style="font-size:20px;margin:0 0 12px">Link do zmiany hasła</h1>
      <p>Otrzymano prośbę o zmianę hasła. Link jest ważny przez 60 minut.</p>
      <p><a href="{link}" style="color:#0D5C5C">Ustaw nowe hasło</a></p>
      <p>Jeśli ta prośba nie została złożona, wiadomość można zignorować. Hasło pozostanie bez zmian.</p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)
