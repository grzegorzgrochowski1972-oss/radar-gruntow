"""Zgoda na newsletter, podpisane tokeny i preferencje konta."""

from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from app.config import newsletter_signing_secret, public_base_url
from app.db import connect, ensure_db

log = logging.getLogger(__name__)

CONSENT_TEXT = "Chcę otrzymywać bezpłatny cotygodniowy newsletter o gruntach, przepisach i inwestycjach"
CONSENT_TEXT_VERSION = "2026-12-30-v1"
INVITE_TEXT = (
    "Dostępny jest bezpłatny cotygodniowy newsletter o gruntach, przepisach i inwestycjach. "
    "Zapis wymaga osobnej zgody i można go wyłączyć w każdej chwili."
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sign(payload: str) -> str:
    digest = hmac.new(
        newsletter_signing_secret().encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return digest


def make_token(kind: str, *parts: Any) -> str:
    payload = kind + ":" + ":".join(str(part) for part in parts)
    return payload + ":" + _sign(payload)


def parse_token(token: str, expected_kind: str) -> list[str] | None:
    raw = (token or "").strip()
    if not raw or ":" not in raw:
        return None
    payload, signature = raw.rsplit(":", 1)
    if not hmac.compare_digest(_sign(payload), signature):
        return None
    bits = payload.split(":")
    if not bits or bits[0] != expected_kind:
        return None
    return bits[1:]


def unsubscribe_token(user_id: int, email: str) -> str:
    return make_token("unsub", int(user_id), (email or "").strip().lower())


def approve_token(issue_id: int) -> str:
    return make_token("approve", int(issue_id))


def reject_token(issue_id: int) -> str:
    return make_token("reject", int(issue_id))


def unsubscribe_url(user_id: int, email: str) -> str:
    token = unsubscribe_token(user_id, email)
    return f"{public_base_url()}/newsletter/wypisz?token={quote(token, safe='')}"


def approve_url(issue_id: int) -> str:
    return f"{public_base_url()}/newsletter/zatwierdz?token={quote(approve_token(issue_id), safe='')}"


def reject_url(issue_id: int) -> str:
    return f"{public_base_url()}/newsletter/odrzuc?token={quote(reject_token(issue_id), safe='')}"


def list_unsubscribe_headers(user_id: int, email: str) -> dict[str, str]:
    url = unsubscribe_url(user_id, email)
    return {
        "List-Unsubscribe": f"<{url}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }


def get_prefs(user_id: int) -> dict[str, Any] | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id, email, newsletter_opt_in, newsletter_consent_at,
                   newsletter_consent_source, newsletter_consent_text_version,
                   newsletter_unsubscribed_at, newsletter_invite_dismissed_at
            FROM users
            WHERE id = %s
            """,
            (user_id,),
        ).fetchone()
    if not row:
        return None
    return _prefs_dict(row)


def get_prefs_by_email(email: str) -> dict[str, Any] | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id, email, newsletter_opt_in, newsletter_consent_at,
                   newsletter_consent_source, newsletter_consent_text_version,
                   newsletter_unsubscribed_at, newsletter_invite_dismissed_at
            FROM users
            WHERE LOWER(email) = LOWER(%s)
            """,
            (email,),
        ).fetchone()
    if not row:
        return None
    return _prefs_dict(row)


def public_prefs(user_id: int) -> dict[str, Any]:
    prefs = get_prefs(user_id) or {}
    opted = bool(prefs.get("opt_in"))
    dismissed = prefs.get("invite_dismissed_at") is not None
    consented = prefs.get("consent_at") is not None
    show_invite = (not opted) and (not dismissed) and (not consented)
    return {
        "opt_in": opted,
        "consent_at": prefs.get("consent_at"),
        "consent_source": prefs.get("consent_source"),
        "consent_text_version": prefs.get("consent_text_version"),
        "consent_text": CONSENT_TEXT,
        "show_invite": show_invite,
        "invite_text": INVITE_TEXT,
        "archive_url": "/newsletter",
    }


def set_consent(
    user_id: int,
    *,
    opt_in: bool,
    source: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    ensure_db()
    stamp = now or _now()
    with connect() as conn:
        if opt_in:
            conn.execute(
                """
                UPDATE users
                SET newsletter_opt_in = TRUE,
                    newsletter_consent_at = %s,
                    newsletter_consent_source = %s,
                    newsletter_consent_text_version = %s,
                    newsletter_unsubscribed_at = NULL,
                    newsletter_invite_dismissed_at = COALESCE(newsletter_invite_dismissed_at, %s)
                WHERE id = %s
                """,
                (stamp, source, CONSENT_TEXT_VERSION, stamp, user_id),
            )
        else:
            conn.execute(
                """
                UPDATE users
                SET newsletter_opt_in = FALSE,
                    newsletter_unsubscribed_at = %s,
                    newsletter_invite_dismissed_at = COALESCE(newsletter_invite_dismissed_at, %s)
                WHERE id = %s
                """,
                (stamp, stamp, user_id),
            )
        conn.commit()
    return public_prefs(user_id)


def dismiss_invite(user_id: int, now: datetime | None = None) -> dict[str, Any]:
    ensure_db()
    stamp = now or _now()
    with connect() as conn:
        conn.execute(
            """
            UPDATE users
            SET newsletter_invite_dismissed_at = COALESCE(newsletter_invite_dismissed_at, %s)
            WHERE id = %s
            """,
            (stamp, user_id),
        )
        conn.commit()
    return public_prefs(user_id)


def unsubscribe_by_token(token: str) -> dict[str, Any] | None:
    parsed = parse_token(token, "unsub")
    if not parsed or len(parsed) < 2:
        return None
    try:
        user_id = int(parsed[0])
    except ValueError:
        return None
    email = parsed[1]
    prefs = get_prefs(user_id)
    if not prefs:
        return None
    if (prefs.get("email") or "").strip().lower() != email:
        return None
    set_consent(user_id, opt_in=False, source="unsubscribe_link")
    return get_prefs(user_id)


def list_subscribers() -> list[dict[str, Any]]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, email
            FROM users
            WHERE newsletter_opt_in = TRUE
              AND is_active = TRUE
            ORDER BY id
            """
        ).fetchall()
    return [{"id": int(row["id"]), "email": row["email"]} for row in rows]


def _prefs_dict(row: dict) -> dict[str, Any]:
    def _iso(value):
        if value is None:
            return None
        if hasattr(value, "isoformat"):
            return value.isoformat()
        return str(value)

    return {
        "id": int(row["id"]),
        "email": row["email"],
        "opt_in": bool(row.get("newsletter_opt_in")),
        "consent_at": _iso(row.get("newsletter_consent_at")),
        "consent_source": row.get("newsletter_consent_source"),
        "consent_text_version": row.get("newsletter_consent_text_version"),
        "unsubscribed_at": row.get("newsletter_unsubscribed_at"),
        "invite_dismissed_at": row.get("newsletter_invite_dismissed_at"),
    }
