"""Klient Paynow REST API v3: podpis HMAC-SHA256, płatność i status."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import uuid
from typing import Any

import httpx

from app.config import paynow_api_key, paynow_env, paynow_signature_key, public_base_url

log = logging.getLogger(__name__)

SANDBOX_URL = "https://api.sandbox.paynow.pl"
PRODUCTION_URL = "https://api.paynow.pl"
REQUEST_TIMEOUT = 20.0
PAYMENT_STATUSES = frozenset(
    {"NEW", "PENDING", "CONFIRMED", "REJECTED", "ERROR", "EXPIRED", "ABANDONED"}
)


class PaynowError(RuntimeError):
    """Paynow nie przyjął żądania albo odpowiedź jest niekompletna."""


def paynow_base_url() -> str:
    return SANDBOX_URL if paynow_env() == "sandbox" else PRODUCTION_URL


def calculate_v3_signature(
    api_key: str,
    signature_key: str,
    idempotency_key: str,
    raw_body_str: str,
    parameters: dict[str, Any] | None = None,
) -> str:
    """Podpis wychodzącego żądania v3. Kolejność kluczy: headers, parameters, body."""
    parameters_dict_sorted: dict[str, Any] = {}
    if parameters:
        for key in sorted(parameters):
            parameters_dict_sorted[key] = parameters[key]
    payload = {
        "headers": {
            "Api-Key": api_key,
            "Idempotency-Key": idempotency_key,
        },
        "parameters": parameters_dict_sorted,
        "body": raw_body_str,
    }
    payload_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    digest = hmac.new(
        signature_key.encode("utf-8"),
        payload_json.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def verify_webhook_signature(
    raw_body_bytes: bytes,
    signature_header: str | None,
    signature_key: str | None = None,
) -> bool:
    key = (signature_key if signature_key is not None else paynow_signature_key()).strip()
    incoming = (signature_header or "").strip()
    if not key or not incoming:
        return False
    expected = base64.b64encode(
        hmac.new(key.encode("utf-8"), raw_body_bytes, hashlib.sha256).digest()
    ).decode("ascii")
    if len(expected) != len(incoming):
        return False
    return hmac.compare_digest(expected, incoming)


def encode_json_body(payload: dict[str, Any]) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def create_payment(
    *,
    amount_grosze: int,
    external_id: str,
    description: str,
    buyer_email: str,
    continue_url: str | None = None,
) -> dict[str, Any]:
    api_key = paynow_api_key()
    signature_key = paynow_signature_key()
    if not api_key or not signature_key:
        raise PaynowError("Płatności online Paynow są w trakcie aktywacji.")
    body = {
        "amount": int(amount_grosze),
        "currency": "PLN",
        "externalId": external_id,
        "description": description,
        "continueUrl": continue_url
        or f"{public_base_url()}/?payment=return&order={external_id}",
        "buyer": {"email": buyer_email, "locale": "pl-PL"},
    }
    raw_body_str = encode_json_body(body)
    idempotency_key = external_id[:45]
    signature = calculate_v3_signature(api_key, signature_key, idempotency_key, raw_body_str)
    headers = {
        "Api-Key": api_key,
        "Idempotency-Key": idempotency_key,
        "Signature": signature,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
            response = client.post(
                f"{paynow_base_url()}/v3/payments",
                headers=headers,
                content=raw_body_str.encode("utf-8"),
            )
    except Exception as exc:
        raise PaynowError("Nie udało się uruchomić płatności.") from exc
    data = _json_or_empty(response)
    if response.status_code >= 400:
        log.warning("Paynow odrzucił utworzenie płatności (HTTP %s).", response.status_code)
        raise PaynowError("Nie udało się uruchomić płatności.")
    redirect_url = data.get("redirectUrl")
    payment_id = data.get("paymentId")
    status = str(data.get("status") or "NEW").upper()
    if not redirect_url or not payment_id:
        raise PaynowError("Nie udało się uruchomić płatności.")
    if status not in PAYMENT_STATUSES:
        status = "NEW"
    return {
        "redirect_url": redirect_url,
        "payment_id": payment_id,
        "status": status,
        "raw_body": raw_body_str,
    }


def get_payment_status(payment_id: str) -> dict[str, Any]:
    api_key = paynow_api_key()
    signature_key = paynow_signature_key()
    if not api_key or not signature_key:
        raise PaynowError("Płatności online Paynow są w trakcie aktywacji.")
    idempotency_key = str(uuid.uuid4())
    signature = calculate_v3_signature(api_key, signature_key, idempotency_key, "")
    headers = {
        "Api-Key": api_key,
        "Idempotency-Key": idempotency_key,
        "Signature": signature,
        "Accept": "application/json",
    }
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
            response = client.get(
                f"{paynow_base_url()}/v3/payments/{payment_id}/status",
                headers=headers,
            )
    except Exception as exc:
        raise PaynowError("Nie udało się odczytać statusu płatności.") from exc
    data = _json_or_empty(response)
    if response.status_code >= 400:
        raise PaynowError("Nie udało się odczytać statusu płatności.")
    status = str(data.get("status") or "").upper()
    if status not in PAYMENT_STATUSES:
        raise PaynowError("Nie udało się odczytać statusu płatności.")
    return {"payment_id": data.get("paymentId") or payment_id, "status": status}


def _json_or_empty(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}
