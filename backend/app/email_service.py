"""Wysyłka maili transakcyjnych przez Resend. Brak klucza nie przerywa rejestracji."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.brand import email_brand_header
from app.config import email_from, public_base_url, resend_api_key

log = logging.getLogger(__name__)

RESEND_URL = "https://api.resend.com/emails"
RESEND_BATCH_URL = "https://api.resend.com/emails/batch"
SEND_TIMEOUT = 15.0
BATCH_TIMEOUT = 30.0


def send_email(
    *,
    to: str,
    subject: str,
    html: str,
    text: str,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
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
    payload: dict[str, Any] = {
        "from": email_from(),
        "to": [to],
        "subject": subject,
        "html": html,
        "text": text,
    }
    if headers:
        payload["headers"] = headers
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


def send_email_batch(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Wysyła paczkę przez API batch Resend. Pusta lista nic nie robi."""
    if not messages:
        return {"ok": True, "sent": True, "skipped": False, "ids": []}
    api_key = resend_api_key()
    if not api_key:
        log.warning("Wysyłka e-mail jest wyłączona: brak RESEND_API_KEY. Paczka newslettera nie wyszła.")
        return {
            "ok": False,
            "sent": False,
            "skipped": True,
            "reason": "missing_api_key",
            "ids": [],
        }
    payload = []
    for item in messages:
        row: dict[str, Any] = {
            "from": email_from(),
            "to": [item["to"]],
            "subject": item["subject"],
            "html": item["html"],
            "text": item["text"],
        }
        if item.get("headers"):
            row["headers"] = item["headers"]
        payload.append(row)
    try:
        with httpx.Client(timeout=BATCH_TIMEOUT) as client:
            response = client.post(
                RESEND_BATCH_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        if response.status_code >= 400:
            log.warning("Dostawca poczty odrzucił paczkę newslettera (HTTP %s).", response.status_code)
            return {
                "ok": False,
                "sent": False,
                "skipped": False,
                "reason": "provider_error",
                "status_code": response.status_code,
                "ids": [],
            }
        body: dict[str, Any] = {}
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                body = parsed
            elif isinstance(parsed, list):
                body = {"data": parsed}
        except ValueError:
            body = {}
        ids = []
        data = body.get("data") if isinstance(body.get("data"), list) else body.get("ids")
        if isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict) and entry.get("id"):
                    ids.append(entry["id"])
                elif isinstance(entry, str):
                    ids.append(entry)
        return {"ok": True, "sent": True, "skipped": False, "ids": ids}
    except Exception:
        log.warning("Paczka newslettera nie została wysłana z powodu błędu połączenia.")
        return {
            "ok": False,
            "sent": False,
            "skipped": False,
            "reason": "network_error",
            "ids": [],
        }


def send_welcome_email(to: str) -> dict[str, Any]:
    base = public_base_url()
    subject = "Konto w serwisie Radar Gruntów zostało utworzone"
    text = (
        "Konto w serwisie Radar Gruntów zostało utworzone.\n\n"
        "Konto działa na planie Darmowy. Link aktywacyjny został wysłany w osobnej wiadomości. "
        "Po potwierdzeniu adresu e-mail może zostać uruchomiony 7-dniowy bezpłatny okres próbny "
        "(0 zł, bez podawania karty).\n\n"
        f"Serwis: {base}/\n"
        "Po okresie próbnym konto przechodzi na plan Darmowy, chyba że zostanie opłacony Start, Inwestor albo Pro. "
        "Ceny brutto: Start 49 zł / 30 dni, Inwestor 99 zł / 30 dni, Pro 199 zł / 30 dni. "
        "Każdy okres jest opłacany osobno.\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      {email_brand_header()}
      <h1 style="font-size:20px;margin:0 0 12px">Konto zostało utworzone</h1>
      <p>Konto działa na planie Darmowy. Link aktywacyjny został wysłany w osobnej wiadomości.
      Po potwierdzeniu adresu e-mail może zostać uruchomiony 7-dniowy bezpłatny okres próbny
      (0 zł, bez podawania karty).</p>
      <p><a href="{base}/" style="color:#0D5C5C">Otwórz serwis</a></p>
      <p>Po okresie próbnym konto przechodzi na plan Darmowy, chyba że zostanie opłacony Start, Inwestor albo Pro.
      Ceny brutto: Start 49 zł / 30 dni, Inwestor 99 zł / 30 dni, Pro 199 zł / 30 dni.
      Każdy okres jest opłacany osobno.</p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)


def send_verification_email(to: str, token: str) -> dict[str, Any]:
    base = public_base_url()
    link = f"{base}/api/auth/verify-email?token={token}"
    subject = "Link aktywacyjny do konta w serwisie Radar Gruntów"
    text = (
        "Link aktywacyjny został wysłany.\n\n"
        "Konto działa na planie Darmowy do czasu potwierdzenia adresu e-mail. "
        "Link jest ważny przez 48 godzin i działa tylko raz.\n\n"
        f"Potwierdzenie adresu: {link}\n\n"
        "Jeśli konto nie było zakładane, wiadomość można pominąć.\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      {email_brand_header()}
      <h1 style="font-size:20px;margin:0 0 12px">Link aktywacyjny został wysłany</h1>
      <p>Konto działa na planie Darmowy do czasu potwierdzenia adresu e-mail.
      Link jest ważny przez 48 godzin i działa tylko raz.</p>
      <p><a href="{link}" style="color:#0D5C5C">Potwierdź adres e-mail</a></p>
      <p>Jeśli konto nie było zakładane, wiadomość można pominąć.</p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)


def send_payment_confirmation_email(
    to: str, *, amount_pln: int, paid_until, product_code: str | None = None
) -> dict[str, Any]:
    from app.trial import pl_date

    base = public_base_url()
    until_label = ""
    if paid_until is not None:
        until_label = pl_date(paid_until) if hasattr(paid_until, "astimezone") or hasattr(paid_until, "tzinfo") else str(paid_until)
        try:
            until_label = pl_date(paid_until)
        except Exception:
            until_label = str(paid_until)
    subject = "Płatność za dostęp do serwisu Radar Gruntów została potwierdzona"
    if product_code == "report_pdf":
        access_line = "Raport PDF działki jest dostępny w koncie.\n\n"
    else:
        access_line = (
            "Dostęp został przedłużony"
            + (f" (do {until_label})" if until_label else "")
            + ".\n\n"
        )
    text = (
        "Płatność została potwierdzona.\n\n"
        f"Kwota: {amount_pln} zł.\n"
        + access_line
        + "Usługa cyfrowa jest aktywowana automatycznie po potwierdzeniu płatności.\n"
        "Faktura zostanie wystawiona na dane podane przy płatności. "
        "W razie potrzeby można napisać na kontakt@radargruntow.pl.\n\n"
        f"Serwis: {base}/\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      {email_brand_header()}
      <h1 style="font-size:20px;margin:0 0 12px">Płatność została potwierdzona</h1>
      <p>Kwota: <strong>{amount_pln} zł</strong>.</p>
      <p>{"Raport PDF działki jest dostępny w koncie." if product_code == "report_pdf" else f"Dostęp został przedłużony{f' (do {until_label})' if until_label else ''}."}</p>
      <p>Usługa cyfrowa jest aktywowana automatycznie po potwierdzeniu płatności.</p>
      <p>Faktura zostanie wystawiona na dane podane przy płatności.
      W razie potrzeby można napisać na <a href="mailto:kontakt@radargruntow.pl">kontakt@radargruntow.pl</a>.</p>
      <p><a href="{base}/" style="color:#0D5C5C">Otwórz serwis</a></p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)


def send_market_listing_email(to: str, item: dict[str, Any]) -> dict[str, Any]:
    base = public_base_url()
    listing_link = f"{base}/?ogloszenie={item.get('id')}"
    title = item.get("title") or "Ogłoszenie działki"
    price = _pl_money(item.get("price_pln"))
    rate = _pl_money(item.get("price_per_m2"))
    median = _pl_money(item.get("rcn_median_per_m2"))
    discount = _pl_money(item.get("discount_pct"))
    source = item.get("source_url") or ""
    subject = "Nowe ogłoszenie działki spełnia zapisany próg rabatu"
    parcel_line = ""
    if item.get("teryt"):
        parcel_line = f"Działka: {base}/?teryt={item['teryt']}\n"
    text = (
        "Pojawiło się nowe ogłoszenie działki, które spełnia zapisany próg rabatu.\n\n"
        f"{title}\n"
        f"Cena: {price} zł\n"
        f"Stawka: {rate} zł/m²\n"
        f"Mediana RCN: {median} zł/m²\n"
        f"Rabat względem mediany RCN: {discount}%\n"
        f"Lokalizacja: {item.get('location_text') or item.get('gmina') or 'brak w ogłoszeniu'}\n\n"
        f"Źródło: {source}\n"
        f"Karta w serwisie: {listing_link}\n"
        f"{parcel_line}\n"
        "To jest orientacja z Rejestru Cen Nieruchomości, a nie operat szacunkowy.\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      {email_brand_header()}
      <h1 style="font-size:20px;margin:0 0 12px">Nowe ogłoszenie działki</h1>
      <p>Pojawiło się ogłoszenie, które spełnia zapisany próg rabatu.</p>
      <p><strong>{_escape(title)}</strong></p>
      <p>Cena: {price} zł<br/>Stawka: {rate} zł/m²<br/>Mediana RCN: {median} zł/m²<br/>
      Rabat względem mediany RCN: {discount}%</p>
      <p><a href="{_escape(source)}" style="color:#0D5C5C">Otwórz źródło ogłoszenia</a><br/>
      <a href="{listing_link}" style="color:#0D5C5C">Otwórz kartę w serwisie</a></p>
      <p>To jest orientacja z Rejestru Cen Nieruchomości, a nie operat szacunkowy.</p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)


def _pl_money(value) -> str:
    if value is None:
        return "brak"
    number = float(value)
    if abs(number - round(number)) < 0.001:
        return f"{int(round(number)):,}".replace(",", " ")
    return f"{number:,.2f}".replace(",", " ").replace(".", ",")


def _escape(value: str) -> str:
    return (
        str(value or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def send_tender_opportunity_email(to: str, item: dict[str, Any]) -> dict[str, Any]:
    from urllib.parse import quote

    base = public_base_url()
    title = item.get("title") or "Ogłoszenie sprzedaży gruntu"
    price = _pl_money(item.get("price_total"))
    area = _pl_money(item.get("area_m2"))
    rate = _pl_money(item.get("price_per_m2"))
    median = _pl_money(item.get("rcn_median_per_m2"))
    transactions = _pl_money(item.get("rcn_transactions"))
    discount = _pl_money(item.get("discount_pct"))
    deadline = item.get("deadline") or "brak w ogłoszeniu"
    source = item.get("url") or ""
    place_bits = []
    if item.get("gmina"):
        place_bits.append(str(item["gmina"]))
    if item.get("obreb"):
        place_bits.append(f"obręb {item['obreb']}")
    parcels = item.get("parcel_numbers") or []
    if parcels:
        place_bits.append("działka " + ", ".join(str(part) for part in parcels if part))
    elif item.get("teryt"):
        place_bits.append(str(item["teryt"]))
    place = ", ".join(place_bits) if place_bits else "brak w ogłoszeniu"
    teryt = (item.get("teryt") or "").strip()
    card = f"{base}/?teryt={quote(teryt, safe='')}" if teryt else f"{base}/"
    card_label = "Karta działki" if teryt else "Lista przetargów"
    subject = "Okazja z przetargu spełnia zapisany próg rabatu"
    text = (
        "Na liście przetargów jest pozycja, która spełnia zapisany próg rabatu.\n\n"
        f"{title}\n"
        f"Gmina / obręb / działka: {place}\n"
        f"Cena wywoławcza: {price} zł\n"
        f"Powierzchnia: {area} m²\n"
        f"Stawka: {rate} zł/m²\n"
        f"Mediana RCN: {median} zł/m²\n"
        f"Liczba transakcji RCN: {transactions}\n"
        f"Rabat względem mediany RCN: {discount}%\n"
        f"Termin przetargu: {deadline}\n\n"
        f"Źródło: {source}\n"
        f"{card_label}: {card}\n\n"
        "To jest orientacja z Rejestru Cen Nieruchomości, a nie operat szacunkowy.\n"
        "W przetargu cena wywoławcza może wzrosnąć.\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      {email_brand_header()}
      <h1 style="font-size:20px;margin:0 0 12px">Okazja z przetargu</h1>
      <p>Na liście przetargów jest pozycja, która spełnia zapisany próg rabatu.</p>
      <p><strong>{_escape(title)}</strong></p>
      <p>Gmina / obręb / działka: {_escape(place)}<br/>
      Cena wywoławcza: {price} zł<br/>Powierzchnia: {area} m²<br/>
      Stawka: {rate} zł/m²<br/>Mediana RCN: {median} zł/m²<br/>
      Liczba transakcji RCN: {transactions}<br/>
      Rabat względem mediany RCN: {discount}%<br/>
      Termin przetargu: {_escape(str(deadline))}</p>
      <p><a href="{_escape(source)}" style="color:#0D5C5C">Otwórz źródło ogłoszenia</a><br/>
      <a href="{_escape(card)}" style="color:#0D5C5C">{card_label}</a></p>
      <p>To jest orientacja z Rejestru Cen Nieruchomości, a nie operat szacunkowy.
      W przetargu cena wywoławcza może wzrosnąć.</p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)


def send_inbound_listing_email(to: str, item: dict[str, Any]) -> dict[str, Any]:
    base = public_base_url()
    title = item.get("title") or "Ogłoszenie działki"
    price = _pl_money(item.get("price_pln"))
    rate = _pl_money(item.get("price_per_m2"))
    median = _pl_money(item.get("rcn_median_per_m2"))
    discount = _pl_money(item.get("discount_pct"))
    source = item.get("source_url") or ""
    subject = "Ogłoszenie z powiadomienia e-mail spełnia zapisany próg rabatu"
    text = (
        "Z przekazanego alertu wyodrębniono ogłoszenie, które spełnia zapisany próg rabatu.\n\n"
        f"{title}\n"
        f"Cena: {price} zł\n"
        f"Stawka: {rate} zł/m²\n"
        f"Mediana RCN: {median} zł/m²\n"
        f"Rabat względem mediany RCN: {discount}%\n"
        f"Lokalizacja: {item.get('location_text') or 'brak w ogłoszeniu'}\n\n"
        "Źródło: z powiadomień e-mail\n"
        f"Ogłoszenie: {source}\n"
        f"Lista w serwisie: {base}/\n\n"
        "To jest orientacja z Rejestru Cen Nieruchomości, a nie operat szacunkowy.\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      {email_brand_header()}
      <h1 style="font-size:20px;margin:0 0 12px">Okazja z powiadomienia e-mail</h1>
      <p>Z przekazanego alertu wyodrębniono ogłoszenie, które spełnia zapisany próg rabatu.</p>
      <p><strong>{_escape(title)}</strong></p>
      <p>Cena: {price} zł<br/>Stawka: {rate} zł/m²<br/>Mediana RCN: {median} zł/m²<br/>
      Rabat względem mediany RCN: {discount}%</p>
      <p>Źródło: z powiadomień e-mail<br/>
      <a href="{_escape(source)}" style="color:#0D5C5C">Otwórz ogłoszenie</a><br/>
      <a href="{base}/" style="color:#0D5C5C">Otwórz serwis</a></p>
      <p>To jest orientacja z Rejestru Cen Nieruchomości, a nie operat szacunkowy.</p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)


def send_renewal_reminder_email(
    to: str, *, plan_name: str, ends_at, pay_label: str, pay_url: str
) -> dict[str, Any]:
    from app.trial import pl_date

    until_label = ""
    if ends_at is not None:
        try:
            until_label = pl_date(ends_at) if not isinstance(ends_at, str) else ends_at
        except Exception:
            until_label = str(ends_at)
    subject = "Opłacony okres w serwisie Radar Gruntów wkrótce się kończy"
    text = (
        f"Opłacony okres planu {plan_name} wkrótce się kończy"
        + (f" ({until_label})" if until_label else "")
        + ".\n\n"
        "Płatność nie odnawia się automatycznie. Kolejny okres można opłacić tutaj:\n"
        f"{pay_url}\n\n"
        f"{pay_label}\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      {email_brand_header()}
      <h1 style="font-size:20px;margin:0 0 12px">Opłacony okres wkrótce się kończy</h1>
      <p>Opłacony okres planu {plan_name} wkrótce się kończy{f" ({until_label})" if until_label else ""}.</p>
      <p>Płatność nie odnawia się automatycznie.</p>
      <p><a href="{pay_url}" style="color:#0D5C5C">Opłać kolejny okres</a></p>
      <p>{pay_label}</p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)


def send_invoice_email(
    to: str, *, number: str | None, amount_pln, pdf_url: str | None
) -> dict[str, Any]:
    base = public_base_url()
    number_label = number or "bez numeru"
    amount_label = _pl_money(amount_pln)
    link = pdf_url or f"{base}/"
    subject = "Faktura za płatność w serwisie Radar Gruntów"
    text = (
        "Faktura została wystawiona.\n\n"
        f"Numer: {number_label}\n"
        f"Kwota brutto: {amount_label} zł\n"
        f"PDF: {link}\n\n"
        "Faktura została wysłana na adres e-mail podany przy płatności.\n"
        f"Konto: {base}/\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      {email_brand_header()}
      <h1 style="font-size:20px;margin:0 0 12px">Faktura została wystawiona</h1>
      <p>Numer: <strong>{_escape(str(number_label))}</strong><br/>
      Kwota brutto: <strong>{amount_label} zł</strong></p>
      <p><a href="{_escape(str(link))}" style="color:#0D5C5C">Pobierz fakturę PDF</a></p>
      <p>Faktura została wysłana na adres e-mail podany przy płatności.</p>
      <p><a href="{base}/" style="color:#0D5C5C">Otwórz serwis</a></p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)


def send_password_reset_email(to: str, token: str) -> dict[str, Any]:
    base = public_base_url()
    link = f"{base}/?reset_token={token}"
    subject = "Link do zmiany hasła w serwisie Radar Gruntów"
    text = (
        "Otrzymano prośbę o zmianę hasła w serwisie Radar Gruntów.\n\n"
        f"Link do zmiany hasła (ważny 60 minut):\n{link}\n\n"
        "Jeśli ta prośba nie została złożona, wiadomość można zignorować. Hasło pozostanie bez zmian.\n"
    )
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      {email_brand_header()}
      <h1 style="font-size:20px;margin:0 0 12px">Link do zmiany hasła</h1>
      <p>Otrzymano prośbę o zmianę hasła. Link jest ważny przez 60 minut.</p>
      <p><a href="{link}" style="color:#0D5C5C">Ustaw nowe hasło</a></p>
      <p>Jeśli ta prośba nie została złożona, wiadomość można zignorować. Hasło pozostanie bez zmian.</p>
    </div>
    """
    return send_email(to=to, subject=subject, html=html, text=text)
