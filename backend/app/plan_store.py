"""Zapis obserwacji, zdarzeń planu i jednorazowych alertów."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from psycopg.types.json import Json

from app.db import connect, ensure_db


def upsert_watch(
    subscriber_id: int,
    *,
    kind: str,
    gmina_teryt: str,
    teryt: str | None = None,
    commune: str | None = None,
    county: str | None = None,
) -> dict:
    ensure_db()
    parcel = (teryt or "").strip() if kind == "parcel" else ""
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO plan_watches (subscriber_id, kind, gmina_teryt, teryt, commune, county)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (subscriber_id, kind, gmina_teryt, teryt) DO UPDATE SET
                commune = COALESCE(EXCLUDED.commune, plan_watches.commune),
                county = COALESCE(EXCLUDED.county, plan_watches.county)
            RETURNING id, subscriber_id, kind, gmina_teryt, teryt, commune, county, created_at
            """,
            (subscriber_id, kind, gmina_teryt, parcel, commune, county),
        ).fetchone()
        conn.commit()
    return _watch_dict(row)


def delete_watch(subscriber_id: int, watch_id: int) -> bool:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            DELETE FROM plan_watches
            WHERE id = %s AND subscriber_id = %s
            RETURNING id
            """,
            (watch_id, subscriber_id),
        ).fetchone()
        conn.commit()
    return row is not None


def list_watches(subscriber_id: int) -> list[dict]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, subscriber_id, kind, gmina_teryt, teryt, commune, county, created_at
            FROM plan_watches
            WHERE subscriber_id = %s
            ORDER BY created_at DESC, id DESC
            """,
            (subscriber_id,),
        ).fetchall()
    return [_watch_dict(row) for row in rows]


def watched_gmina_codes() -> list[str]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT gmina_teryt FROM plan_watches ORDER BY gmina_teryt"
        ).fetchall()
    return [row["gmina_teryt"] for row in rows]


def watches_for_gmina(gmina_teryt: str) -> list[dict]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, subscriber_id, kind, gmina_teryt, teryt, commune, county, created_at
            FROM plan_watches
            WHERE gmina_teryt = %s
            ORDER BY subscriber_id, id
            """,
            (gmina_teryt,),
        ).fetchall()
    return [_watch_dict(row) for row in rows]


def parcel_watches_for_gmina(gmina_teryt: str) -> list[dict]:
    return [item for item in watches_for_gmina(gmina_teryt) if item["kind"] == "parcel" and item.get("teryt")]


def get_snapshot(source_key: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT source_key, fingerprint, payload, fetched_at, last_error, last_error_at
            FROM plan_source_snapshots
            WHERE source_key = %s
            """,
            (source_key,),
        ).fetchone()
    if not row:
        return None
    payload = row["payload"]
    return {
        "source_key": row["source_key"],
        "fingerprint": row["fingerprint"],
        "payload": payload,
        "fetched_at": row["fetched_at"].isoformat() if row.get("fetched_at") else None,
        "last_error": row.get("last_error"),
        "last_error_at": row["last_error_at"].isoformat() if row.get("last_error_at") else None,
    }


def save_snapshot_success(source_key: str, fingerprint: str, payload: dict) -> dict | None:
    """Zapisuje udany odczyt. Zwraca poprzedni snapshot, jeśli był."""
    ensure_db()
    previous = get_snapshot(source_key)
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO plan_source_snapshots (source_key, fingerprint, payload, fetched_at, last_error, last_error_at)
            VALUES (%s, %s, %s, NOW(), NULL, NULL)
            ON CONFLICT (source_key) DO UPDATE SET
                fingerprint = EXCLUDED.fingerprint,
                payload = EXCLUDED.payload,
                fetched_at = NOW(),
                last_error = NULL,
                last_error_at = NULL
            """,
            (source_key, fingerprint, Json(payload)),
        )
        conn.commit()
    return previous


def save_snapshot_failure(source_key: str, error: str) -> None:
    """Zapisuje błąd. Nie tworzy pustego snapshotu, gdy źródła jeszcze nie odczytano."""
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE plan_source_snapshots
            SET last_error = %s, last_error_at = NOW()
            WHERE source_key = %s
            """,
            (error[:500], source_key),
        )
        conn.commit()


def insert_event(item: dict) -> dict | None:
    """Nowe zdarzenie albo None, gdy ten event_key już jest."""
    ensure_db()
    deadline = item.get("deadline")
    if isinstance(deadline, str) and deadline:
        deadline = date.fromisoformat(deadline[:10])
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO plan_events (
                event_key, gmina_teryt, commune, county, plan_kind, event_type,
                title, source_url, source_name, deadline, published_at, baseline, payload
            )
            VALUES (
                %(event_key)s, %(gmina_teryt)s, %(commune)s, %(county)s, %(plan_kind)s, %(event_type)s,
                %(title)s, %(source_url)s, %(source_name)s, %(deadline)s, %(published_at)s, %(baseline)s, %(payload)s
            )
            ON CONFLICT (event_key) DO NOTHING
            RETURNING id, event_key, gmina_teryt, commune, county, plan_kind, event_type,
                      title, source_url, source_name, deadline, published_at, detected_at, baseline, payload
            """,
            {
                "event_key": item["event_key"],
                "gmina_teryt": item["gmina_teryt"],
                "commune": item.get("commune"),
                "county": item.get("county"),
                "plan_kind": item["plan_kind"],
                "event_type": item["event_type"],
                "title": item["title"],
                "source_url": item.get("source_url"),
                "source_name": item.get("source_name"),
                "deadline": deadline,
                "published_at": item.get("published_at"),
                "baseline": bool(item.get("baseline")),
                "payload": Json(item.get("payload") or {}),
            },
        ).fetchone()
        conn.commit()
    if not row:
        return None
    return _event_dict(row)


def list_events(
    *,
    gmina_teryt: str | None = None,
    county: str | None = None,
    plan_kind: str | None = None,
    event_type: str | None = None,
    limit: int = 100,
) -> list[dict]:
    ensure_db()
    clauses = ["TRUE"]
    params: dict[str, Any] = {"limit": max(1, min(limit, 300))}
    if gmina_teryt:
        clauses.append("gmina_teryt = %(gmina)s")
        params["gmina"] = gmina_teryt[:6]
    if county:
        clauses.append("county = %(county)s")
        params["county"] = county
    if plan_kind:
        clauses.append("plan_kind = %(plan_kind)s")
        params["plan_kind"] = plan_kind
    if event_type:
        clauses.append("event_type = %(event_type)s")
        params["event_type"] = event_type
    query = f"""
        SELECT id, event_key, gmina_teryt, commune, county, plan_kind, event_type,
               title, source_url, source_name, deadline, published_at, detected_at, baseline, payload
        FROM plan_events
        WHERE {" AND ".join(clauses)}
        ORDER BY COALESCE(published_at, detected_at) DESC, id DESC
        LIMIT %(limit)s
    """
    with connect() as conn:
        rows = conn.execute(query, params).fetchall()
    events = [_event_dict(row) for row in rows]
    impacts = impacts_for_events([item["id"] for item in events])
    for item in events:
        item["impacts"] = impacts.get(item["id"], [])
    return events


def pending_events_for_gmina(gmina_teryt: str) -> list[dict]:
    events = list_events(gmina_teryt=gmina_teryt, limit=40)
    pending = [
        item
        for item in events
        if item["event_type"] in {"przystapienie", "wylozenie", "konsultacje"}
    ]
    return pending[:12]


def save_impact(event_id: int, teryt: str, diff: dict) -> dict:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO plan_parcel_impacts (
                event_id, teryt, old_zone, new_zone, old_class, new_class, change_kind, details
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (event_id, teryt) DO UPDATE SET
                old_zone = EXCLUDED.old_zone,
                new_zone = EXCLUDED.new_zone,
                old_class = EXCLUDED.old_class,
                new_class = EXCLUDED.new_class,
                change_kind = EXCLUDED.change_kind,
                details = EXCLUDED.details,
                computed_at = NOW()
            RETURNING id, event_id, teryt, old_zone, new_zone, old_class, new_class, change_kind, details, computed_at
            """,
            (
                event_id,
                teryt,
                diff.get("old_zone"),
                diff.get("new_zone"),
                diff.get("old_class"),
                diff.get("new_class"),
                diff.get("change_kind") or "brak_danych",
                Json(diff),
            ),
        ).fetchone()
        conn.commit()
    return _impact_dict(row)


def impacts_for_events(event_ids: list[int]) -> dict[int, list[dict]]:
    if not event_ids:
        return {}
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, event_id, teryt, old_zone, new_zone, old_class, new_class, change_kind, details, computed_at
            FROM plan_parcel_impacts
            WHERE event_id = ANY(%s)
            ORDER BY teryt
            """,
            (event_ids,),
        ).fetchall()
    grouped: dict[int, list[dict]] = {}
    for row in rows:
        grouped.setdefault(int(row["event_id"]), []).append(_impact_dict(row))
    return grouped


def impacts_for_parcel(teryt: str) -> list[dict]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT i.id, i.event_id, i.teryt, i.old_zone, i.new_zone, i.old_class, i.new_class,
                   i.change_kind, i.details, i.computed_at
            FROM plan_parcel_impacts i
            WHERE i.teryt = %s
            ORDER BY i.computed_at DESC
            LIMIT 20
            """,
            (teryt,),
        ).fetchall()
    return [_impact_dict(row) for row in rows]


def claim_alert(subscriber_id: int, event_id: int) -> int | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO plan_alert_deliveries (subscriber_id, event_id)
            VALUES (%s, %s)
            ON CONFLICT (subscriber_id, event_id) DO NOTHING
            RETURNING id
            """,
            (subscriber_id, event_id),
        ).fetchone()
        conn.commit()
    if not row:
        return None
    return int(row["id"])


def mark_alert_sent(
    claim_id: int,
    *,
    telegram_message_id: int | None = None,
    telegram: bool = False,
    email: bool = False,
) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE plan_alert_deliveries
            SET telegram_sent_at = CASE WHEN %s THEN NOW() ELSE telegram_sent_at END,
                email_sent_at = CASE WHEN %s THEN NOW() ELSE email_sent_at END,
                telegram_message_id = COALESCE(%s, telegram_message_id)
            WHERE id = %s
            """,
            (telegram, email, telegram_message_id, claim_id),
        )
        conn.commit()


def release_alert(claim_id: int) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            DELETE FROM plan_alert_deliveries
            WHERE id = %s AND telegram_sent_at IS NULL AND email_sent_at IS NULL
            """,
            (claim_id,),
        )
        conn.commit()


def alert_subscribers_for_event(event: dict) -> list[dict]:
    """Abonenci obserwujący gminę albo działkę w tej gminie, z aktywnym planem."""
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT
                s.id, s.email, s.telegram_chat_id, s.plan_code,
                s.trial_ends_at, s.paid_ends_at
            FROM plan_watches w
            JOIN subscribers s ON s.id = w.subscriber_id
            WHERE w.gmina_teryt = %s
              AND (
                (
                  COALESCE(NULLIF(BTRIM(s.plan_code), ''), 'trial') = 'trial'
                  AND s.trial_ends_at IS NOT NULL
                  AND s.trial_ends_at > NOW()
                )
                OR (
                  s.plan_code IN ('start', 'inwestor', 'pro', 'comp', 'promo', 'regular')
                  AND s.paid_ends_at IS NOT NULL
                  AND s.paid_ends_at > NOW()
                )
              )
            ORDER BY s.id
            """,
            (event["gmina_teryt"],),
        ).fetchall()
    result = []
    for row in rows:
        result.append(
            {
                "id": int(row["id"]),
                "email": row.get("email"),
                "telegram_chat_id": None if row["telegram_chat_id"] is None else int(row["telegram_chat_id"]),
            }
        )
    return result


def source_status() -> list[dict]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT source_key, fingerprint, fetched_at, last_error, last_error_at
            FROM plan_source_snapshots
            ORDER BY source_key
            """
        ).fetchall()
    return [
        {
            "source_key": row["source_key"],
            "fetched_at": row["fetched_at"].isoformat() if row.get("fetched_at") else None,
            "last_error": row.get("last_error"),
            "last_error_at": row["last_error_at"].isoformat() if row.get("last_error_at") else None,
            "ok": not row.get("last_error"),
        }
        for row in rows
    ]


def _watch_dict(row: dict) -> dict:
    teryt = row.get("teryt") or ""
    return {
        "id": int(row["id"]),
        "subscriber_id": int(row["subscriber_id"]),
        "kind": row["kind"],
        "gmina_teryt": row["gmina_teryt"],
        "teryt": teryt or None,
        "commune": row.get("commune"),
        "county": row.get("county"),
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
    }


def _event_dict(row: dict) -> dict:
    deadline = row.get("deadline")
    published = row.get("published_at")
    detected = row.get("detected_at")
    payload = row.get("payload") or {}
    return {
        "id": int(row["id"]),
        "event_key": row["event_key"],
        "gmina_teryt": row["gmina_teryt"],
        "commune": row.get("commune"),
        "county": row.get("county"),
        "plan_kind": row["plan_kind"],
        "event_type": row["event_type"],
        "title": row["title"],
        "source_url": row.get("source_url"),
        "source_name": row.get("source_name"),
        "deadline": deadline.isoformat() if isinstance(deadline, date) else deadline,
        "published_at": published.isoformat() if isinstance(published, datetime) else published,
        "detected_at": detected.isoformat() if isinstance(detected, datetime) else detected,
        "baseline": bool(row.get("baseline")),
        "payload": payload,
    }


def _impact_dict(row: dict) -> dict:
    computed = row.get("computed_at")
    details = row.get("details") or {}
    return {
        "id": int(row["id"]),
        "event_id": int(row["event_id"]),
        "teryt": row["teryt"],
        "old_zone": row.get("old_zone"),
        "new_zone": row.get("new_zone"),
        "old_class": row.get("old_class"),
        "new_class": row.get("new_class"),
        "change_kind": row.get("change_kind"),
        "przeznaczenie_changed": (row.get("change_kind") == "zmiana_przeznaczenia"),
        "summary": details.get("summary") if isinstance(details, dict) else None,
        "details": details,
        "computed_at": computed.isoformat() if isinstance(computed, datetime) else computed,
    }
