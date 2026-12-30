"""Zapis wydań newslettera, pozycji i dostaw."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from psycopg.types.json import Json

from app.db import connect, ensure_db

DRAFT_TTL = timedelta(days=3)
STATUSES = ("draft", "approved", "sending", "sent", "rejected", "expired")


def count_sent_issues() -> int:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM newsletter_issues WHERE status = 'sent'"
        ).fetchone()
    return int(row["n"] if row else 0)


def get_issue(issue_id: int) -> dict[str, Any] | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute("SELECT * FROM newsletter_issues WHERE id = %s", (issue_id,)).fetchone()
    return _issue_dict(row) if row else None


def get_issue_by_week(week_key: str) -> dict[str, Any] | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM newsletter_issues WHERE week_key = %s",
            (week_key,),
        ).fetchone()
    return _issue_dict(row) if row else None


def list_sent_issues(limit: int = 52) -> list[dict[str, Any]]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM newsletter_issues
            WHERE status = 'sent'
            ORDER BY sent_at DESC NULLS LAST, id DESC
            LIMIT %s
            """,
            (max(1, min(limit, 200)),),
        ).fetchall()
    return [_issue_dict(row) for row in rows]


def seen_item_keys() -> set[str]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT i.item_key
            FROM newsletter_items i
            JOIN newsletter_issues s ON s.id = i.issue_id
            WHERE s.status IN ('sent', 'sending', 'approved', 'draft')
            """
        ).fetchall()
    return {row["item_key"] for row in rows}


def save_issue(
    *,
    week_key: str,
    status: str,
    subject: str,
    html: str,
    text_body: str,
    content: dict,
    approval_required: bool,
    expires_at: datetime | None,
) -> dict[str, Any]:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO newsletter_issues (
                week_key, status, subject, html, text_body, content,
                approval_required, expires_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (week_key) DO UPDATE SET
                status = EXCLUDED.status,
                subject = EXCLUDED.subject,
                html = EXCLUDED.html,
                text_body = EXCLUDED.text_body,
                content = EXCLUDED.content,
                approval_required = EXCLUDED.approval_required,
                expires_at = EXCLUDED.expires_at
            RETURNING *
            """,
            (
                week_key,
                status,
                subject,
                html,
                text_body,
                Json(content),
                approval_required,
                expires_at,
            ),
        ).fetchone()
        issue_id = int(row["id"])
        conn.execute("DELETE FROM newsletter_items WHERE issue_id = %s", (issue_id,))
        for section in content.get("sections") or []:
            for item in section.get("items") or []:
                conn.execute(
                    """
                    INSERT INTO newsletter_items (
                        issue_id, section, item_key, title, summary,
                        item_date, source_url, source_name
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (issue_id, item_key) DO NOTHING
                    """,
                    (
                        issue_id,
                        item.get("section") or section.get("id"),
                        item.get("item_key"),
                        item.get("title") or "",
                        item.get("summary"),
                        item.get("item_date"),
                        item.get("source_url"),
                        item.get("source_name"),
                    ),
                )
        conn.commit()
    return get_issue(issue_id) or _issue_dict(row)


def update_issue_status(issue_id: int, status: str, **fields) -> dict[str, Any] | None:
    ensure_db()
    allowed = {
        "approved_at",
        "sending_at",
        "sent_at",
        "owner_preview_sent_at",
        "last_error",
        "html",
        "text_body",
        "subject",
    }
    sets = ["status = %s"]
    params: list[Any] = [status]
    for key, value in fields.items():
        if key not in allowed:
            continue
        sets.append(f"{key} = %s")
        params.append(value)
    params.append(issue_id)
    with connect() as conn:
        conn.execute(
            f"UPDATE newsletter_issues SET {', '.join(sets)} WHERE id = %s",
            params,
        )
        conn.commit()
    return get_issue(issue_id)


def expire_stale_drafts(now: datetime | None = None) -> int:
    ensure_db()
    current = now or datetime.now(timezone.utc)
    with connect() as conn:
        rows = conn.execute(
            """
            UPDATE newsletter_issues
            SET status = 'expired'
            WHERE status = 'draft'
              AND expires_at IS NOT NULL
              AND expires_at < %s
            RETURNING id
            """,
            (current,),
        ).fetchall()
        conn.commit()
    return len(rows)


def reserve_delivery(
    *,
    issue_id: int,
    email: str,
    kind: str,
    user_id: int | None = None,
) -> dict[str, Any]:
    ensure_db()
    cleaned = (email or "").strip().lower()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO newsletter_deliveries (issue_id, user_id, email, kind, status)
            VALUES (%s, %s, %s, %s, 'pending')
            ON CONFLICT (issue_id, email, kind) DO UPDATE SET
                updated_at = NOW()
            RETURNING *
            """,
            (issue_id, user_id, cleaned, kind),
        ).fetchone()
        conn.commit()
    return dict(row)


def mark_delivery(
    delivery_id: int,
    *,
    status: str,
    provider_id: str | None = None,
    error: str | None = None,
) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE newsletter_deliveries
            SET status = %s,
                provider_id = COALESCE(%s, provider_id),
                last_error = %s,
                attempts = attempts + 1,
                sent_at = CASE WHEN %s = 'sent' THEN NOW() ELSE sent_at END,
                updated_at = NOW()
            WHERE id = %s
            """,
            (status, provider_id, error, status, delivery_id),
        )
        conn.commit()


def pending_deliveries(issue_id: int, kind: str) -> list[dict[str, Any]]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM newsletter_deliveries
            WHERE issue_id = %s AND kind = %s AND status IN ('pending', 'failed')
            ORDER BY id
            """,
            (issue_id, kind),
        ).fetchall()
    return [dict(row) for row in rows]


def record_provider_event(
    *,
    event_type: str,
    email: str | None,
    provider_email_id: str | None,
    payload: dict | None,
) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO newsletter_events (provider_email_id, event_type, email, payload)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (provider_email_id, event_type) WHERE provider_email_id IS NOT NULL
            DO NOTHING
            """,
            (provider_email_id, event_type, email, Json(payload or {})),
        )
        if event_type in {"email.bounced", "email.complained"} and provider_email_id:
            conn.execute(
                """
                UPDATE newsletter_deliveries
                SET status = %s, updated_at = NOW()
                WHERE provider_id = %s
                """,
                ("bounced" if event_type == "email.bounced" else "complained", provider_email_id),
            )
        conn.commit()


def _issue_dict(row: dict | None) -> dict[str, Any] | None:
    if not row:
        return None
    item = dict(row)
    for key in (
        "created_at",
        "approved_at",
        "sending_at",
        "sent_at",
        "expires_at",
        "owner_preview_sent_at",
    ):
        value = item.get(key)
        if hasattr(value, "isoformat"):
            item[key] = value.isoformat()
    return item
