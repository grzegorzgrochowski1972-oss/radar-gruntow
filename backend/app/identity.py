"""Losowy klucz zapisu. W bazie zostaje tylko skrót, nie hasło."""

from __future__ import annotations

import hashlib
import secrets


def new_access_token() -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)
    return raw, hash_secret(raw)


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
