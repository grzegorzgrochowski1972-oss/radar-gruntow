"""Klient API Fakturowni. Token idzie wyłącznie w nagłówku Authorization."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

import httpx

from app.config import fakturownia_api_token, fakturownia_base_url, fakturownia_enabled

log = logging.getLogger(__name__)

REQUEST_TIMEOUT = 8.0


class FakturowniaError(RuntimeError):
    """Fakturownia nie przyjęła żądania albo odpowiedź jest niekompletna."""


def create_invoice(payload: dict[str, Any]) -> dict[str, Any]:
    data = _request("POST", "/invoices.json", json_body={"invoice": payload})
    if not isinstance(data, dict) or not data.get("id"):
        raise FakturowniaError("Fakturownia nie zwróciła identyfikatora faktury.")
    return data


def find_invoice_by_oid(oid: str) -> dict[str, Any] | None:
    encoded = quote(oid, safe="")
    data = _request("GET", f"/invoices.json?oid={encoded}")
    items: list[Any]
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict) and isinstance(data.get("invoices"), list):
        items = data["invoices"]
    else:
        items = []
    for item in items:
        if isinstance(item, dict) and str(item.get("oid") or "") == oid and item.get("id"):
            return item
    if items and isinstance(items[0], dict) and items[0].get("id") and len(items) == 1:
        return items[0]
    return None


def send_invoice_by_email(invoice_id: int, email: str | None = None) -> dict[str, Any]:
    params = ["email_pdf=true"]
    if email:
        params.append(f"email_to={quote(email, safe='@.+-_')}")
    query = "&".join(params)
    data = _request("POST", f"/invoices/{int(invoice_id)}/send_by_email.json?{query}")
    return data if isinstance(data, dict) else {"ok": True}


def fetch_invoice_pdf(invoice_id: int) -> bytes:
    if not fakturownia_enabled():
        raise FakturowniaError("Fakturownia nie jest skonfigurowana.")
    url = f"{fakturownia_base_url()}/invoices/{int(invoice_id)}.pdf"
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
            response = client.get(url, headers=_headers())
    except Exception as exc:
        raise FakturowniaError("Nie udało się pobrać PDF faktury.") from exc
    if response.status_code >= 400 or not response.content:
        log.warning("Fakturownia nie oddała PDF faktury (HTTP %s).", response.status_code)
        raise FakturowniaError("Nie udało się pobrać PDF faktury.")
    return response.content


def public_invoice_urls(token: str | None) -> tuple[str | None, str | None]:
    value = (token or "").strip()
    base = fakturownia_base_url()
    if not value or not base:
        return None, None
    view = f"{base}/invoice/{value}"
    return view, f"{view}.pdf"


def _headers() -> dict[str, str]:
    token = fakturownia_api_token()
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def _request(method: str, path: str, json_body: dict[str, Any] | None = None) -> Any:
    if not fakturownia_enabled():
        raise FakturowniaError("Fakturownia nie jest skonfigurowana.")
    url = f"{fakturownia_base_url()}{path}"
    if "api_token=" in url:
        raise FakturowniaError("Token API nie może być przekazywany w adresie.")
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
            response = client.request(method, url, headers=_headers(), json=json_body)
    except Exception as exc:
        raise FakturowniaError("Nie udało się połączyć z Fakturownią.") from exc
    if response.status_code >= 400:
        log.warning("Fakturownia odrzuciła żądanie %s (HTTP %s).", path.split("?")[0], response.status_code)
        raise FakturowniaError("Fakturownia odrzuciła żądanie.")
    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError:
        return {}
