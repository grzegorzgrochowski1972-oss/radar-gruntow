"""Ochrona okresu próbnego: skróty urządzenia i adresu IP, bez zapisu surowych wartości."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets

DEVICE_COOKIE_NAME = "rg_device"
DEVICE_HEADER = "x-device-id"
DEVICE_MAX_AGE = 400 * 86400
TRIAL_CLAIM_DAYS = 90
_DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")

DISPOSABLE_TRIAL_MESSAGE = (
    "Adres e-mail został potwierdzony. Konto pozostaje na planie Darmowy. "
    "Dla adresów z tymczasową pocztą okres próbny nie jest uruchamiany."
)
TRIAL_USED_MESSAGE = (
    "Adres e-mail został potwierdzony. Okres próbny był już wykorzystany. "
    "Konto pozostaje na planie Darmowy."
)
TRIAL_STARTED_MESSAGE = (
    "Adres e-mail został potwierdzony. Uruchomiono 7-dniowy okres próbny."
)
ALREADY_VERIFIED_MESSAGE = "Adres e-mail jest już potwierdzony."


def new_device_id() -> str:
    return secrets.token_urlsafe(24)


def valid_device_id(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text or not _DEVICE_RE.fullmatch(text):
        return None
    return text


def abuse_hash(kind: str, value: str) -> str:
    secret = (os.environ.get("TRIAL_ABUSE_SECRET") or "radar-gruntow-trial-abuse").encode("utf-8")
    payload = f"{kind}:{value}".encode("utf-8")
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()


def device_hash(device_id: str) -> str:
    return abuse_hash("device", device_id)


def ip_hash(ip: str) -> str:
    return abuse_hash("ip", ip)
