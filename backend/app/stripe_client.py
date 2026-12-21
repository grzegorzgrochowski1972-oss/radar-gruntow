"""Cienki klient Stripe na httpx. Bez klucza nic nie woła sieci."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from app.config import stripe_secret_key, stripe_webhook_secret

STRIPE_API = "https://api.stripe.com"
STRIPE_TIMEOUT = 20.0
SIGNATURE_TOLERANCE_SECONDS = 300


class StripeError(Exception):
    def __init__(self, message: str, status_code: int = 502, payload: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload or {}


class StripeSignatureError(ValueError):
    """Brak albo nieprawidłowy podpis webhooka."""


def stripe_request(method: str, path: str, data: dict | None = None) -> dict:
    secret = stripe_secret_key()
    if not secret:
        raise StripeError("Płatności online są w trakcie aktywacji.", status_code=503)
    url = path if path.startswith("http") else f"{STRIPE_API}{path}"
    headers = {"Authorization": f"Bearer {secret}"}
    body = None
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        body = urlencode(_flatten(data), doseq=True)
    try:
        with httpx.Client(timeout=STRIPE_TIMEOUT) as client:
            response = client.request(method.upper(), url, headers=headers, content=body)
    except Exception as exc:
        raise StripeError("Nie udało się połączyć z operatorem płatności.") from exc
    payload: dict[str, Any]
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code >= 400:
        message = "Nie udało się uruchomić płatności."
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict) and error.get("message"):
            message = "Nie udało się uruchomić płatności."
        raise StripeError(message, status_code=response.status_code, payload=payload)
    if not isinstance(payload, dict):
        raise StripeError("Nie udało się uruchomić płatności.")
    return payload


def verify_webhook_signature(
    payload: bytes,
    signature_header: str | None,
    *,
    secret: str | None = None,
    now: int | None = None,
    tolerance: int = SIGNATURE_TOLERANCE_SECONDS,
) -> dict:
    webhook_secret = (secret if secret is not None else stripe_webhook_secret()).strip()
    if not webhook_secret:
        raise StripeSignatureError("Brak sekretu webhooka płatności.")
    if not signature_header or not signature_header.strip():
        raise StripeSignatureError("Brak podpisu webhooka płatności.")
    timestamp, signatures = _parse_signature_header(signature_header)
    current = int(now if now is not None else time.time())
    if abs(current - timestamp) > tolerance:
        raise StripeSignatureError("Podpis webhooka płatności jest nieaktualny.")
    signed = f"{timestamp}.".encode("utf-8") + payload
    expected = hmac.new(webhook_secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, item) for item in signatures):
        raise StripeSignatureError("Podpis webhooka płatności jest nieprawidłowy.")
    try:
        event = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StripeSignatureError("Treść webhooka płatności jest nieprawidłowa.") from exc
    if not isinstance(event, dict):
        raise StripeSignatureError("Treść webhooka płatności jest nieprawidłowa.")
    return event


def sign_webhook_payload(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    ts = int(timestamp if timestamp is not None else time.time())
    signed = f"{ts}.".encode("utf-8") + payload
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def _parse_signature_header(header: str) -> tuple[int, list[str]]:
    timestamp = None
    signatures: list[str] = []
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError as exc:
                raise StripeSignatureError("Podpis webhooka płatności jest nieprawidłowy.") from exc
        elif key == "v1" and value:
            signatures.append(value)
    if timestamp is None or not signatures:
        raise StripeSignatureError("Podpis webhooka płatności jest nieprawidłowy.")
    return timestamp, signatures


def _flatten(value: Any, prefix: str = "") -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for key, nested in value.items():
            path = f"{prefix}[{key}]" if prefix else str(key)
            items.extend(_flatten(nested, path))
        return items
    if isinstance(value, (list, tuple)):
        for index, nested in enumerate(value):
            items.extend(_flatten(nested, f"{prefix}[{index}]"))
        return items
    if value is None:
        return items
    if isinstance(value, bool):
        items.append((prefix, "true" if value else "false"))
        return items
    items.append((prefix, str(value)))
    return items
