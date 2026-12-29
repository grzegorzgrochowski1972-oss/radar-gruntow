"""Zapis skrzynki odbiorczej, potwierdzeń i śladu przyjętych alertów. Bez treści maili."""

from __future__ import annotations

import secrets
from typing import Any

from app.config import inbound_mail_domain
from app.db import connect, ensure_db


def new_local_part() -> str:
    return secrets.token_hex(16)


def mailbox_address(local_part: str) -> str:
    return f"{local_part}@{inbound_mail_domain()}"


def get_or_create_mailbox(subscriber_id: int) -> dict:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT subscriber_id, local_part, created_at, rotated_at
            FROM inbound_mailboxes
            WHERE subscriber_id = %s
            """,
            (subscriber_id,),
        ).fetchone()
        if row is None:
            local_part = new_local_part()
            row = conn.execute(
                """
                INSERT INTO inbound_mailboxes (subscriber_id, local_part)
                VALUES (%s, %s)
                RETURNING subscriber_id, local_part, created_at, rotated_at
                """,
                (subscriber_id, local_part),
            ).fetchone()
            conn.commit()
    return _mailbox_dict(row)


def rotate_mailbox(subscriber_id: int) -> dict:
    ensure_db()
    local_part = new_local_part()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO inbound_mailboxes (subscriber_id, local_part, rotated_at)
            VALUES (%s, %s, NOW())
            ON CONFLICT (subscriber_id) DO UPDATE SET
                local_part = EXCLUDED.local_part,
                rotated_at = NOW()
            RETURNING subscriber_id, local_part, created_at, rotated_at
            """,
            (subscriber_id, local_part),
        ).fetchone()
        conn.commit()
    return _mailbox_dict(row)


def get_mailbox_by_local_part(local_part: str) -> dict | None:
    ensure_db()
    needle = (local_part or "").strip().lower()
    if not needle:
        return None
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
                m.subscriber_id, m.local_part, m.created_at, m.rotated_at,
                s.email, s.discount_threshold_pct, s.telegram_chat_id,
                s.plan_code, s.trial_started_at, s.trial_ends_at,
                s.paid_started_at, s.paid_ends_at, s.promo_used, s.area_label
            FROM inbound_mailboxes m
            JOIN subscribers s ON s.id = m.subscriber_id
            WHERE LOWER(m.local_part) = %s
            """,
            (needle,),
        ).fetchone()
    if not row:
        return None
    item = _mailbox_dict(row)
    item.update(
        {
            "email": row.get("email"),
            "discount_threshold_pct": None
            if row.get("discount_threshold_pct") is None
            else float(row["discount_threshold_pct"]),
            "telegram_chat_id": None if row.get("telegram_chat_id") is None else int(row["telegram_chat_id"]),
            "plan_code": row.get("plan_code") or "trial",
            "trial_started_at": row.get("trial_started_at"),
            "trial_ends_at": row.get("trial_ends_at"),
            "paid_started_at": row.get("paid_started_at"),
            "paid_ends_at": row.get("paid_ends_at"),
            "promo_used": bool(row.get("promo_used")),
            "area": row.get("area_label"),
            "id": int(row["subscriber_id"]),
        }
    )
    return item


def save_confirmation(subscriber_id: int, payload: dict) -> dict:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO inbound_confirmations (
                subscriber_id, provider, confirmation_code, confirmation_url, subject
            )
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, subscriber_id, provider, confirmation_code, confirmation_url, subject, created_at
            """,
            (
                subscriber_id,
                payload.get("provider"),
                payload.get("confirmation_code"),
                payload.get("confirmation_url"),
                payload.get("subject"),
            ),
        ).fetchone()
        conn.commit()
    return _confirmation_dict(row)


def list_confirmations(subscriber_id: int) -> list[dict]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, subscriber_id, provider, confirmation_code, confirmation_url, subject, created_at
            FROM inbound_confirmations
            WHERE subscriber_id = %s AND dismissed_at IS NULL
            ORDER BY created_at DESC, id DESC
            LIMIT 10
            """,
            (subscriber_id,),
        ).fetchall()
    return [_confirmation_dict(row) for row in rows]


def dismiss_confirmation(subscriber_id: int, confirmation_id: int) -> bool:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE inbound_confirmations
            SET dismissed_at = NOW()
            WHERE id = %s AND subscriber_id = %s AND dismissed_at IS NULL
            RETURNING id
            """,
            (confirmation_id, subscriber_id),
        ).fetchone()
        conn.commit()
    return row is not None


def receipt_exists(provider_email_id: str | None) -> bool:
    if not provider_email_id:
        return False
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT id FROM inbound_receipts WHERE provider_email_id = %s",
            (provider_email_id,),
        ).fetchone()
    return row is not None


def count_recent_receipts(local_part: str, *, minutes: int = 60) -> int:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM inbound_receipts
            WHERE local_part = %s AND received_at > NOW() - (%s * INTERVAL '1 minute')
            """,
            (local_part, minutes),
        ).fetchone()
    return int(row["n"] if row else 0)


def save_receipt(*, local_part: str, provider_email_id: str | None, listing_count: int, status: str) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO inbound_receipts (local_part, provider_email_id, listing_count, status)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (provider_email_id) WHERE provider_email_id IS NOT NULL DO NOTHING
            """,
            (local_part, provider_email_id, listing_count, status),
        )
        conn.commit()


def find_inbound_listing(subscriber_id: int, canonical_key: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id, source_url, title, canonical_key
            FROM private_listings
            WHERE subscriber_id = %s AND canonical_key = %s AND source_kind = 'email_alert'
            """,
            (subscriber_id, canonical_key),
        ).fetchone()
    return dict(row) if row else None


def claim_inbound_alert(subscriber_id: int, listing_id: int) -> int | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO inbound_listing_alerts (subscriber_id, listing_id)
            VALUES (%s, %s)
            ON CONFLICT (subscriber_id, listing_id) DO NOTHING
            RETURNING id
            """,
            (subscriber_id, listing_id),
        ).fetchone()
        conn.commit()
    return None if row is None else int(row["id"])


def mark_inbound_alert_sent(claim_id: int, *, telegram_sent: bool, email_sent: bool) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE inbound_listing_alerts
            SET telegram_sent = %s, email_sent = %s, sent_at = NOW()
            WHERE id = %s
            """,
            (telegram_sent, email_sent, claim_id),
        )
        conn.commit()


def release_inbound_alert(claim_id: int) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            "DELETE FROM inbound_listing_alerts WHERE id = %s AND sent_at IS NULL",
            (claim_id,),
        )
        conn.commit()


def _mailbox_dict(row: dict) -> dict:
    created = row.get("created_at")
    rotated = row.get("rotated_at")
    local_part = row["local_part"]
    return {
        "subscriber_id": int(row["subscriber_id"]),
        "local_part": local_part,
        "address": mailbox_address(local_part),
        "created_at": created.isoformat() if created is not None else None,
        "rotated_at": rotated.isoformat() if rotated is not None else None,
    }


def _confirmation_dict(row: dict) -> dict[str, Any]:
    created = row.get("created_at")
    return {
        "id": int(row["id"]),
        "provider": row.get("provider"),
        "confirmation_code": row.get("confirmation_code"),
        "confirmation_url": row.get("confirmation_url"),
        "subject": row.get("subject"),
        "created_at": created.isoformat() if created is not None else None,
    }
