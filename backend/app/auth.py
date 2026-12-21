"""Sesja konta: ciasteczko HttpOnly i odczyt zalogowanego użytkownika."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import Request, Response

from app.config import SESSION_COOKIE_NAME, SESSION_DAYS, public_base_url
from app.db import get_session_user, get_subscriber_for_user
from app.identity import hash_secret, new_access_token
from app.seo import CANONICAL_HOST, normalize_host, request_host

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "testserver"})


def session_expiry(now: datetime | None = None) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current + timedelta(days=SESSION_DAYS)


def reset_expiry(now: datetime | None = None) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    from app.config import PASSWORD_RESET_MINUTES

    return current + timedelta(minutes=PASSWORD_RESET_MINUTES)


def new_session_token() -> tuple[str, str]:
    return new_access_token()


def cookie_secure(request: Request) -> bool:
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if forwarded == "https":
        return True
    if request.url.scheme == "https":
        return True
    host = request_host(request.headers)
    public = public_base_url()
    if public.startswith("https://") and host == CANONICAL_HOST:
        return True
    if host in _LOCAL_HOSTS or normalize_host(host) in _LOCAL_HOSTS:
        return False
    return False


def set_session_cookie(response: Response, request: Request, raw_token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=cookie_secure(request),
        max_age=SESSION_DAYS * 86400,
        path="/",
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=cookie_secure(request),
    )


def session_token_from_request(request: Request) -> str | None:
    raw = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw or not raw.strip():
        return None
    return raw.strip()


def current_user(request: Request) -> dict | None:
    raw = session_token_from_request(request)
    if not raw:
        return None
    try:
        return get_session_user(hash_secret(raw))
    except Exception:
        return None


def current_subscriber(request: Request) -> dict | None:
    user = current_user(request)
    if not user:
        return None
    try:
        return get_subscriber_for_user(user)
    except Exception:
        return None
