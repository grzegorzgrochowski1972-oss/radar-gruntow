"""Weryfikacja webhooka Resend (Svix) i pobranie treści odebranej wiadomości."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
from typing import Any

import httpx

from app.config import resend_api_key, resend_inbound_webhook_secret
from app.inbound_mail import INBOUND_MAX_CHARS

log = logging.getLogger(__name__)

RESEND_RECEIVING_URL = "https://api.resend.com/emails/receiving/{email_id}"
FETCH_TIMEOUT = 12.0
TIMESTAMP_TOLERANCE_SEC = 300


class InboundWebhookError(ValueError):
    """Webhook nie przeszedł weryfikacji albo nie da się odczytać wiadomości."""


def verify_resend_signature(
    raw_body: bytes,
    headers: dict[str, str],
    *,
    secret: str | None = None,
    now: float | None = None,
) -> bool:
    key_raw = (secret if secret is not None else resend_inbound_webhook_secret()).strip()
    if not key_raw:
        return False
    lowered = {str(key).lower(): str(value) for key, value in headers.items()}
    msg_id = (lowered.get("svix-id") or lowered.get("webhook-id") or "").strip()
    timestamp = (lowered.get("svix-timestamp") or lowered.get("webhook-timestamp") or "").strip()
    signature_header = (lowered.get("svix-signature") or lowered.get("webhook-signature") or "").strip()
    if not msg_id or not timestamp or not signature_header:
        return False
    try:
        stamped = int(timestamp)
    except ValueError:
        return False
    current = time.time() if now is None else now
    if abs(current - stamped) > TIMESTAMP_TOLERANCE_SEC:
        return False
    try:
        secret_bytes = _secret_bytes(key_raw)
    except Exception:
        return False
    signed = msg_id.encode("utf-8") + b"." + timestamp.encode("utf-8") + b"." + raw_body
    expected = base64.b64encode(hmac.new(secret_bytes, signed, hashlib.sha256).digest()).decode("ascii")
    for candidate in signature_header.split():
        version, _, value = candidate.partition(",")
        if version != "v1" or not value:
            continue
        if len(value) != len(expected):
            continue
        if hmac.compare_digest(value, expected):
            return True
    return False


def fetch_received_email(email_id: str, *, http: httpx.Client | None = None) -> dict[str, Any]:
    api_key = resend_api_key()
    if not api_key:
        raise InboundWebhookError("Brak RESEND_API_KEY, więc nie da się pobrać treści wiadomości.")
    url = RESEND_RECEIVING_URL.format(email_id=email_id)
    own = http is None
    client = http or httpx.Client(timeout=FETCH_TIMEOUT)
    try:
        response = client.get(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise InboundWebhookError("Nie udało się pobrać treści odebranej wiadomości.") from exc
    finally:
        if own:
            client.close()
    if response.status_code >= 400:
        log.warning("Dostawca poczty nie oddał treści wiadomości przychodzącej (HTTP %s).", response.status_code)
        raise InboundWebhookError("Nie udało się pobrać treści odebranej wiadomości.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise InboundWebhookError("Odpowiedź z treścią wiadomości jest nieczytelna.") from exc
    html = payload.get("html") or ""
    text = payload.get("text") or ""
    if len(html) + len(text) > INBOUND_MAX_CHARS:
        html = html[:INBOUND_MAX_CHARS]
        text = text[: max(0, INBOUND_MAX_CHARS - len(html))]
    return {
        "id": payload.get("id") or email_id,
        "from": payload.get("from"),
        "to": payload.get("to") or [],
        "received_for": payload.get("received_for") or [],
        "subject": payload.get("subject"),
        "html": html,
        "text": text,
        "attachments": payload.get("attachments") or [],
    }


def _secret_bytes(secret: str) -> bytes:
    value = secret.strip()
    if value.startswith("whsec_"):
        value = value[len("whsec_") :]
    return base64.b64decode(value)
