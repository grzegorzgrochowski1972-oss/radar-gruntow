"""Zapis prześwietlonych działek w PostGIS."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Json

from app.config import DATABASE_URL, SCHEMA_PATH

_ready = False


def connect():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def init_db() -> None:
    global _ready
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with connect() as conn:
        for statement in sql.split(";"):
            if statement.strip():
                conn.execute(statement)
        _backfill_email_identity(conn)
        conn.commit()
    _ready = True


def _backfill_email_identity(conn) -> None:
    """Istniejące konta zostają potwierdzone. Nowe konta po tej migracji czekają na link."""
    from app.email_identity import canonical_email

    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE name = %s",
        ("email_verification_existing",),
    ).fetchone()
    if not applied:
        conn.execute(
            """
            UPDATE users
            SET email_verified_at = COALESCE(email_verified_at, created_at, NOW())
            WHERE email_verified_at IS NULL
            """
        )
        conn.execute(
            "INSERT INTO schema_migrations (name) VALUES (%s)",
            ("email_verification_existing",),
        )
    rows = conn.execute(
        "SELECT id, email FROM users WHERE canonical_email IS NULL OR BTRIM(canonical_email) = ''"
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE users SET canonical_email = %s WHERE id = %s",
            (canonical_email(row["email"]), row["id"]),
        )
    subscribers = conn.execute(
        "SELECT id, email FROM subscribers WHERE canonical_email IS NULL OR BTRIM(canonical_email) = ''"
    ).fetchall()
    for row in subscribers:
        conn.execute(
            "UPDATE subscribers SET canonical_email = %s WHERE id = %s",
            (canonical_email(row["email"]), row["id"]),
        )


def ensure_db() -> None:
    if not _ready:
        init_db()


def upsert_parcel(summary: dict, report: dict, wkt: str) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO parcels (
                teryt, voivodeship, county, commune, precinct, parcel_number,
                area_m2, has_mpzp, has_protected_soil, direct_public_road_access,
                neighbors_100m, rcn_median_per_m2, geom, report, analyzed_at
            )
            VALUES (
                %(teryt)s, %(voivodeship)s, %(county)s, %(commune)s, %(precinct)s, %(parcel_number)s,
                %(area_m2)s, %(has_mpzp)s, %(has_protected_soil)s, %(direct_public_road_access)s,
                %(neighbors_100m)s, %(rcn_median_per_m2)s,
                ST_Multi(ST_GeomFromText(%(wkt)s, 2180)),
                %(report)s, NOW()
            )
            ON CONFLICT (teryt) DO UPDATE SET
                voivodeship = EXCLUDED.voivodeship,
                county = EXCLUDED.county,
                commune = EXCLUDED.commune,
                precinct = EXCLUDED.precinct,
                parcel_number = EXCLUDED.parcel_number,
                area_m2 = EXCLUDED.area_m2,
                has_mpzp = EXCLUDED.has_mpzp,
                has_protected_soil = EXCLUDED.has_protected_soil,
                direct_public_road_access = EXCLUDED.direct_public_road_access,
                neighbors_100m = EXCLUDED.neighbors_100m,
                rcn_median_per_m2 = EXCLUDED.rcn_median_per_m2,
                geom = EXCLUDED.geom,
                report = EXCLUDED.report,
                analyzed_at = NOW()
            """,
            {**summary, "wkt": wkt, "report": Json(report)},
        )
        conn.commit()


def update_parcel_report(teryt: str, report: dict) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            "UPDATE parcels SET report = %s WHERE teryt = %s",
            (Json(report), teryt),
        )
        conn.commit()


def get_parcel(teryt: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT teryt, report, analyzed_at
            FROM parcels
            WHERE teryt = %s
            """,
            (teryt,),
        ).fetchone()
    if not row:
        return None
    report = row["report"]
    report["analyzed_at"] = row["analyzed_at"].isoformat()
    return report


def list_parcels(filters: dict[str, Any]) -> list[dict]:
    ensure_db()
    clauses = ["TRUE"]
    params: dict[str, Any] = {}
    if filters.get("min_area") is not None:
        clauses.append("area_m2 >= %(min_area)s")
        params["min_area"] = filters["min_area"]
    if filters.get("max_area") is not None:
        clauses.append("area_m2 <= %(max_area)s")
        params["max_area"] = filters["max_area"]
    if filters.get("max_price_m2") is not None:
        clauses.append("rcn_median_per_m2 IS NOT NULL AND rcn_median_per_m2 <= %(max_price_m2)s")
        params["max_price_m2"] = filters["max_price_m2"]
    if filters.get("only_no_mpzp"):
        clauses.append("has_mpzp = FALSE")
    if filters.get("exclude_soil_1_3"):
        clauses.append("has_protected_soil IS NOT TRUE")
    if filters.get("require_road"):
        clauses.append("direct_public_road_access = TRUE")
    if filters.get("min_neighbors") is not None:
        clauses.append("neighbors_100m IS NOT NULL AND neighbors_100m >= %(min_neighbors)s")
        params["min_neighbors"] = filters["min_neighbors"]
    if filters.get("commune"):
        clauses.append("LOWER(COALESCE(commune, '')) LIKE %(commune)s")
        params["commune"] = f"%{str(filters['commune']).strip().lower()}%"
    if filters.get("county"):
        clauses.append("LOWER(COALESCE(county, '')) LIKE %(county)s")
        params["county"] = f"%{str(filters['county']).strip().lower()}%"
    if filters.get("near_forest"):
        clauses.append(
            """
            EXISTS (
                SELECT 1
                FROM jsonb_array_elements(COALESCE(report->'surroundings'->'items', '[]'::jsonb)) AS item
                WHERE item->>'kind' = 'forest'
                  AND COALESCE((item->>'distance_m')::float, 999999) <= 1000
            )
            """
        )
    if filters.get("require_power"):
        clauses.append(
            "report->'utilities'->'gesut'->'networks'->'power'->>'status' IN ('crosses', 'boundary', 'nearby')"
        )
    if filters.get("radius_km") and filters.get("commune"):
        clauses.append(
            """
            ST_DWithin(
                geom::geography,
                (
                    SELECT ST_Centroid(ST_Collect(geom))::geography
                    FROM parcels AS place
                    WHERE LOWER(COALESCE(place.commune, '')) LIKE %(commune)s
                ),
                %(radius_m)s
            )
            """
        )
        params["radius_m"] = float(filters["radius_km"]) * 1000
    query = f"""
        SELECT
            teryt, county, commune, precinct, parcel_number,
            area_m2, has_mpzp, has_protected_soil, direct_public_road_access,
            neighbors_100m, rcn_median_per_m2, analyzed_at,
            ST_X(ST_Transform(ST_Centroid(geom), 4326)) AS lon,
            ST_Y(ST_Transform(ST_Centroid(geom), 4326)) AS lat
        FROM parcels
        WHERE {" AND ".join(clauses)}
        ORDER BY analyzed_at DESC
        LIMIT 200
    """
    with connect() as conn:
        rows = conn.execute(query, params).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        if item.get("area_m2") is not None:
            item["area_m2"] = float(item["area_m2"])
        if item.get("rcn_median_per_m2") is not None:
            item["rcn_median_per_m2"] = float(item["rcn_median_per_m2"])
        if item.get("analyzed_at") is not None:
            item["analyzed_at"] = item["analyzed_at"].isoformat()
        if item.get("lon") is not None:
            item["lon"] = float(item["lon"])
        if item.get("lat") is not None:
            item["lat"] = float(item["lat"])
        result.append(item)
    return result


def _num(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


def save_asking_price(teryt: str, comparison: dict) -> dict:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO asking_prices (
                teryt, asking_price_pln, area_m2, asking_per_m2,
                rcn_median_per_m2, discount_pct, meets_threshold,
                threshold_pct, comparable, extra_costs_pln
            )
            VALUES (
                %(teryt)s, %(asking_price_pln)s, %(area_m2)s, %(asking_per_m2)s,
                %(rcn_median_per_m2)s, %(discount_pct)s, %(meets_threshold)s,
                %(threshold_pct)s, %(comparable)s, %(extra_costs_pln)s
            )
            RETURNING id, created_at
            """,
            {"teryt": teryt, **comparison},
        ).fetchone()
        conn.commit()
    return {
        "id": row["id"],
        "teryt": teryt,
        "created_at": row["created_at"].isoformat(),
        **comparison,
        "saved": True,
    }


def latest_asking_input(teryt: str) -> dict | None:
    """Ostatnia wpisana cena. Liczby rabatu liczy się od nowa z aktualnej karty."""
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id, teryt, asking_price_pln, threshold_pct, extra_costs_pln, created_at
            FROM asking_prices
            WHERE teryt = %s
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (teryt,),
        ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "teryt": row["teryt"],
        "asking_price_pln": _num(row["asking_price_pln"]),
        "threshold_pct": _num(row["threshold_pct"]),
        "extra_costs_pln": _num(row["extra_costs_pln"]) or 0,
        "created_at": row["created_at"].isoformat(),
    }


_SUBSCRIBER_COLUMNS = """
    id, email, discount_threshold_pct, area_label, filters,
    trial_started_at, trial_ends_at, telegram_chat_id,
    telegram_username, telegram_display_name, telegram_profile_fetched_at, telegram_test_sent_at,
    plan_code, paid_started_at, paid_ends_at, promo_used,
    billing_period, inwestor_promo_used, renewal_reminded_at,
    user_id, created_at, updated_at
"""


def upsert_subscriber(
    email: str,
    threshold_pct: float,
    area_label: str | None,
    filters: dict | None,
    access_token_hash: str,
    trial_started_at,
    trial_ends_at,
) -> dict:
    """Zapis adresu. Okres próbny startuje tylko wtedy, gdy przekazano jego daty."""
    from app.email_identity import canonical_email

    plan_code = "trial" if trial_started_at is not None and trial_ends_at is not None else "free"
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            INSERT INTO subscribers (
                email, canonical_email, discount_threshold_pct, area_label, filters,
                trial_started_at, trial_ends_at, access_token_hash,
                plan_code, promo_used
            )
            VALUES (
                %(email)s, %(canonical)s, %(threshold)s, %(area)s, %(filters)s,
                %(trial_started)s, %(trial_ends)s, %(token_hash)s,
                %(plan_code)s, FALSE
            )
            ON CONFLICT (email) DO UPDATE SET
                discount_threshold_pct = EXCLUDED.discount_threshold_pct,
                area_label = EXCLUDED.area_label,
                filters = EXCLUDED.filters,
                access_token_hash = EXCLUDED.access_token_hash,
                canonical_email = COALESCE(subscribers.canonical_email, EXCLUDED.canonical_email),
                trial_started_at = COALESCE(subscribers.trial_started_at, EXCLUDED.trial_started_at),
                trial_ends_at = COALESCE(subscribers.trial_ends_at, EXCLUDED.trial_ends_at),
                plan_code = COALESCE(NULLIF(BTRIM(subscribers.plan_code), ''), EXCLUDED.plan_code),
                promo_used = COALESCE(subscribers.promo_used, FALSE),
                updated_at = NOW()
            RETURNING
                {_SUBSCRIBER_COLUMNS}
            """,
            {
                "email": email,
                "canonical": canonical_email(email),
                "threshold": threshold_pct,
                "area": area_label,
                "filters": None if filters is None else Json(filters),
                "trial_started": trial_started_at,
                "trial_ends": trial_ends_at,
                "token_hash": access_token_hash,
                "plan_code": plan_code,
            },
        ).fetchone()
        conn.commit()
    return _subscriber_dict(row, inserted=row["created_at"] == row["updated_at"])


def get_subscriber_by_token_hash(token_hash: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT
                {_SUBSCRIBER_COLUMNS}
            FROM subscribers
            WHERE access_token_hash = %s
            """,
            (token_hash,),
        ).fetchone()
    if not row:
        return None
    return _subscriber_dict(row, inserted=False)


def get_subscriber_by_email(email: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT
                {_SUBSCRIBER_COLUMNS}
            FROM subscribers
            WHERE LOWER(email) = LOWER(%s)
            ORDER BY id
            LIMIT 1
            """,
            (email,),
        ).fetchone()
    if not row:
        return None
    return _subscriber_dict(row, inserted=False)


def get_subscriber_by_user_id(user_id: int) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT
                {_SUBSCRIBER_COLUMNS}
            FROM subscribers
            WHERE user_id = %s
            """,
            (user_id,),
        ).fetchone()
    if not row:
        return None
    return _subscriber_dict(row, inserted=False)


def link_subscriber_user(subscriber_id: int, user_id: int) -> dict:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            UPDATE subscribers
            SET user_id = %s, updated_at = NOW()
            WHERE id = %s
            RETURNING
                {_SUBSCRIBER_COLUMNS}
            """,
            (user_id, subscriber_id),
        ).fetchone()
        conn.commit()
    if not row:
        raise RuntimeError("Nie znaleziono zapisu abonamentu.")
    return _subscriber_dict(row, inserted=False)


def get_subscriber_for_user(user: dict) -> dict | None:
    saved = get_subscriber_by_user_id(user["id"])
    if saved:
        return saved
    saved = get_subscriber_by_email(user["email"])
    if not saved:
        return None
    if saved.get("user_id") in (None, user["id"]):
        return link_subscriber_user(saved["id"], user["id"])
    return saved


def activate_subscriber_plan(
    subscriber_id: int,
    plan_code: str,
    paid_started_at,
    paid_ends_at,
    *,
    promo_used: bool,
    billing_period: str = "month",
) -> dict:
    """Ustawia płatny plan w trybie testowym. Nie rusza trialu ani Telegrama."""
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            UPDATE subscribers
            SET plan_code = %s,
                paid_started_at = %s,
                paid_ends_at = %s,
                promo_used = %s,
                inwestor_promo_used = CASE WHEN %s THEN TRUE ELSE COALESCE(inwestor_promo_used, FALSE) END,
                billing_period = %s,
                renewal_reminded_at = NULL,
                updated_at = NOW()
            WHERE id = %s
            RETURNING
                {_SUBSCRIBER_COLUMNS}
            """,
            (
                plan_code,
                paid_started_at,
                paid_ends_at,
                promo_used,
                promo_used,
                billing_period,
                subscriber_id,
            ),
        ).fetchone()
        conn.commit()
    if not row:
        raise RuntimeError("Nie znaleziono zapisu abonamentu.")
    return _subscriber_dict(row, inserted=False)


def create_link_code(subscriber_id: int, code_hash: str, expires_at) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE telegram_link_codes
            SET expires_at = NOW()
            WHERE subscriber_id = %s
              AND used_at IS NULL
              AND expires_at > NOW()
            """,
            (subscriber_id,),
        )
        conn.execute(
            """
            INSERT INTO telegram_link_codes (code_hash, subscriber_id, expires_at)
            VALUES (%s, %s, %s)
            """,
            (code_hash, subscriber_id, expires_at),
        )
        conn.commit()


def consume_link_code(code_hash: str, chat_id: int, now, profile: dict | None = None) -> dict:
    ensure_db()
    profile = profile or {}
    username = (profile.get("username") or None)
    display_name = (profile.get("display_name") or None)
    with connect() as conn:
        row = conn.execute(
            """
            SELECT code_hash, subscriber_id, expires_at, used_at
            FROM telegram_link_codes
            WHERE code_hash = %s
            FOR UPDATE
            """,
            (code_hash,),
        ).fetchone()
        if row is None:
            conn.rollback()
            return {"ok": False, "reason": "missing"}
        if row["used_at"] is not None:
            conn.rollback()
            return {"ok": False, "reason": "used"}
        expires_at = row["expires_at"]
        if expires_at is not None and expires_at <= now:
            conn.rollback()
            return {"ok": False, "reason": "expired"}
        conn.execute(
            """
            UPDATE subscribers
            SET telegram_chat_id = NULL,
                telegram_linked_at = NULL,
                telegram_username = NULL,
                telegram_display_name = NULL,
                telegram_profile_fetched_at = NULL,
                telegram_test_sent_at = NULL
            WHERE telegram_chat_id = %s AND id <> %s
            """,
            (chat_id, row["subscriber_id"]),
        )
        conn.execute(
            """
            UPDATE subscribers
            SET telegram_chat_id = %s,
                telegram_linked_at = %s,
                telegram_username = %s,
                telegram_display_name = %s,
                telegram_profile_fetched_at = %s,
                telegram_test_sent_at = NULL,
                updated_at = NOW()
            WHERE id = %s
            """,
            (chat_id, now, username, display_name, now, row["subscriber_id"]),
        )
        conn.execute(
            """
            UPDATE telegram_link_codes
            SET used_at = %s
            WHERE code_hash = %s
            """,
            (now, code_hash),
        )
        conn.commit()
    return {"ok": True, "subscriber_id": row["subscriber_id"]}


def save_telegram_profile(subscriber_id: int, *, username: str | None, display_name: str | None, fetched_at) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE subscribers
            SET telegram_username = %s,
                telegram_display_name = %s,
                telegram_profile_fetched_at = %s,
                updated_at = NOW()
            WHERE id = %s
            """,
            (username, display_name, fetched_at, subscriber_id),
        )
        conn.commit()


def unlink_telegram(subscriber_id: int) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE subscribers
            SET telegram_chat_id = NULL,
                telegram_linked_at = NULL,
                telegram_username = NULL,
                telegram_display_name = NULL,
                telegram_profile_fetched_at = NULL,
                telegram_test_sent_at = NULL,
                updated_at = NOW()
            WHERE id = %s
            """,
            (subscriber_id,),
        )
        conn.commit()


def mark_telegram_test_sent(subscriber_id: int, sent_at) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE subscribers
            SET telegram_test_sent_at = %s, updated_at = NOW()
            WHERE id = %s
            """,
            (sent_at, subscriber_id),
        )
        conn.commit()


_ACTIVE_ALERT_SQL = """
                (
                  COALESCE(NULLIF(BTRIM(plan_code), ''), 'trial') = 'trial'
                  AND trial_ends_at IS NOT NULL
                  AND trial_ends_at > NOW()
                )
                OR (
                  plan_code IN ('start', 'inwestor', 'pro', 'comp', 'promo', 'regular')
                  AND paid_ends_at IS NOT NULL
                  AND paid_ends_at > NOW()
                )
"""


def list_notification_candidates() -> list[dict]:
    """Abonenci z Telegramem i planem, który pozwala na alerty."""
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT id, discount_threshold_pct, telegram_chat_id, area_label
            FROM subscribers
            WHERE telegram_chat_id IS NOT NULL
              AND (
                {_ACTIVE_ALERT_SQL}
              )
            ORDER BY id
            """
        ).fetchall()
    return [
        {
            "id": row["id"],
            "discount_threshold_pct": _num(row["discount_threshold_pct"]),
            "telegram_chat_id": int(row["telegram_chat_id"]),
            "area_label": row["area_label"],
        }
        for row in rows
    ]


def claim_opportunity(
    subscriber_id: int,
    teryt: str,
    asking_price_pln,
    discount_pct,
    threshold_pct,
) -> int | None:
    """Rezerwuje wysyłkę. None znaczy, że ta okazja już była zapisana."""
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO opportunity_notifications (
                subscriber_id, teryt, asking_price_pln, discount_pct, threshold_pct
            )
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (subscriber_id, teryt, asking_price_pln) DO NOTHING
            RETURNING id
            """,
            (subscriber_id, teryt, asking_price_pln, discount_pct, threshold_pct),
        ).fetchone()
        conn.commit()
    if not row:
        return None
    return int(row["id"])


def mark_opportunity_sent(claim_id: int, telegram_message_id: int | None) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE opportunity_notifications
            SET sent_at = NOW(), telegram_message_id = %s
            WHERE id = %s
            """,
            (telegram_message_id, claim_id),
        )
        conn.commit()


def release_opportunity(claim_id: int) -> None:
    """Cofa rezerwację, gdy Telegram nie przyjął wiadomości, żeby kolejny zapis mógł spróbować."""
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            DELETE FROM opportunity_notifications
            WHERE id = %s AND sent_at IS NULL
            """,
            (claim_id,),
        )
        conn.commit()


def save_private_listing(item: dict) -> dict:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO private_listings (
                source_url, title, location_text, teryt, price_pln, area_m2,
                price_per_m2, seller_type, seller_signals, rcn_median_per_m2,
                discount_pct, is_opportunity, raw_excerpt, subscriber_id,
                source_kind, portal, canonical_key
            )
            VALUES (
                %(source_url)s, %(title)s, %(location_text)s, %(teryt)s, %(price_pln)s, %(area_m2)s,
                %(price_per_m2)s, %(seller_type)s, %(seller_signals)s, %(rcn_median_per_m2)s,
                %(discount_pct)s, %(is_opportunity)s, %(raw_excerpt)s, %(subscriber_id)s,
                %(source_kind)s, %(portal)s, %(canonical_key)s
            )
            RETURNING id, created_at
            """,
            {
                "source_url": item.get("source_url"),
                "title": item.get("title"),
                "location_text": item.get("location_text"),
                "teryt": item.get("teryt"),
                "price_pln": item.get("price_pln"),
                "area_m2": item.get("area_m2"),
                "price_per_m2": item.get("price_per_m2"),
                "seller_type": item.get("seller_type"),
                "seller_signals": item.get("seller_signals")
                if isinstance(item.get("seller_signals"), str)
                else ", ".join(item.get("seller_signals") or []),
                "rcn_median_per_m2": item.get("rcn_median_per_m2"),
                "discount_pct": item.get("discount_pct"),
                "is_opportunity": bool(item.get("is_opportunity")),
                "raw_excerpt": item.get("raw_excerpt"),
                "subscriber_id": item.get("subscriber_id"),
                "source_kind": item.get("source_kind") or "manual",
                "portal": item.get("portal"),
                "canonical_key": item.get("canonical_key"),
            },
        ).fetchone()
        conn.commit()
    saved = dict(item)
    saved["id"] = row["id"]
    saved["created_at"] = row["created_at"].isoformat()
    saved["saved"] = True
    return saved


def list_private_listings(
    *,
    only_private: bool = False,
    only_opportunities: bool = False,
    subscriber_id: int | None = None,
    min_discount: float | None = None,
) -> list[dict]:
    ensure_db()
    clauses = ["TRUE"]
    params: dict[str, Any] = {}
    if only_private:
        clauses.append("(seller_type = 'prywatne' OR source_kind = 'email_alert')")
    if only_opportunities:
        if min_discount is None:
            clauses.append("is_opportunity = TRUE")
        else:
            clauses.append("discount_pct IS NOT NULL AND discount_pct >= %(min_discount)s")
            params["min_discount"] = min_discount
    if subscriber_id is not None:
        clauses.append("(subscriber_id = %(subscriber_id)s OR subscriber_id IS NULL)")
        params["subscriber_id"] = subscriber_id
    else:
        clauses.append("subscriber_id IS NULL")
    query = f"""
        SELECT
            id, source_url, title, location_text, teryt, price_pln, area_m2,
            price_per_m2, seller_type, seller_signals, rcn_median_per_m2,
            discount_pct, is_opportunity, raw_excerpt, created_at, subscriber_id,
            source_kind, portal, canonical_key
        FROM private_listings
        WHERE {" AND ".join(clauses)}
        ORDER BY created_at DESC, id DESC
        LIMIT 200
    """
    with connect() as conn:
        rows = conn.execute(query, params).fetchall()
    return [_listing_row(row) for row in rows]


def get_private_listing(listing_id: int) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
            id, source_url, title, location_text, teryt, price_pln, area_m2,
            price_per_m2, seller_type, seller_signals, rcn_median_per_m2,
            discount_pct, is_opportunity, raw_excerpt, created_at, subscriber_id,
            source_kind, portal, canonical_key
        FROM private_listings
        WHERE id = %s
            """,
            (listing_id,),
        ).fetchone()
    if not row:
        return None
    return _listing_row(row)


def delete_private_listing(listing_id: int) -> bool:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            "DELETE FROM private_listings WHERE id = %s RETURNING id",
            (listing_id,),
        ).fetchone()
        conn.commit()
    return row is not None


def parcels_with_rcn_for_location(
    *,
    gmina: str | None = None,
    powiat: str | None = None,
    location_text: str | None = None,
) -> list[dict]:
    """Zapisane mediany RCN dla gminy albo powiatu. Pusta lista, gdy nic nie pasuje."""
    ensure_db()
    commune = _place_key(gmina)
    county = _place_key(powiat)
    blob = _place_key(location_text)
    if not commune and not county and not blob:
        return []
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT teryt, commune, county, precinct, rcn_median_per_m2
            FROM parcels
            WHERE rcn_median_per_m2 IS NOT NULL
            ORDER BY analyzed_at DESC
            LIMIT 500
            """
        ).fetchall()
    matched = []
    for row in rows:
        row_commune = _place_key(row.get("commune"))
        row_county = _place_key(row.get("county"))
        row_precinct = _place_key(row.get("precinct"))
        hit = False
        if commune and row_commune and (commune == row_commune or commune in row_commune or row_commune in commune):
            hit = True
        elif county and row_county and (county in row_county or row_county in county):
            hit = True
        elif blob:
            if row_commune and row_commune in blob:
                hit = True
            elif row_county and row_county in blob:
                hit = True
            elif row_precinct and (row_precinct in blob or blob in row_precinct):
                hit = True
        if hit:
            matched.append(
                {
                    "teryt": row["teryt"],
                    "commune": row["commune"],
                    "county": row["county"],
                    "precinct": row.get("precinct"),
                    "rcn_median_per_m2": _num(row["rcn_median_per_m2"]),
                }
            )
    return matched


def _listing_row(row: dict) -> dict:
    item = dict(row)
    for key in ("price_pln", "area_m2", "price_per_m2", "rcn_median_per_m2", "discount_pct"):
        if item.get(key) is not None:
            item[key] = float(item[key])
    if item.get("created_at") is not None:
        item["created_at"] = item["created_at"].isoformat()
    item["is_opportunity"] = bool(item.get("is_opportunity"))
    kind = (item.get("source_kind") or "manual").strip() or "manual"
    item["source_kind"] = kind
    item["source_label"] = "z powiadomień e-mail" if kind == "email_alert" else "wklejone ręcznie"
    return item


def _place_key(value: str | None) -> str:
    text = (value or "").strip().lower()
    for prefix in ("gmina ", "gm. ", "gm ", "powiat ", "pow. ", "pow "):
        if text.startswith(prefix):
            text = text[len(prefix) :]
    return re_sub_spaces(text)


def re_sub_spaces(value: str) -> str:
    return " ".join(value.split())


def _subscriber_dict(row: dict, *, inserted: bool) -> dict:
    plan_code = row.get("plan_code")
    if isinstance(plan_code, str):
        plan_code = plan_code.strip() or None
    return {
        "id": row["id"],
        "discount_threshold_pct": _num(row["discount_threshold_pct"]),
        "area": row["area_label"],
        "filters": row["filters"],
        "trial_started_at": row["trial_started_at"],
        "trial_ends_at": row["trial_ends_at"],
        "telegram_chat_id": None if row["telegram_chat_id"] is None else int(row["telegram_chat_id"]),
        "telegram_username": row.get("telegram_username"),
        "telegram_display_name": row.get("telegram_display_name"),
        "telegram_profile_fetched_at": row.get("telegram_profile_fetched_at"),
        "telegram_test_sent_at": row.get("telegram_test_sent_at"),
        "plan_code": plan_code or "trial",
        "paid_started_at": row.get("paid_started_at"),
        "paid_ends_at": row.get("paid_ends_at"),
        "promo_used": bool(row.get("promo_used") or row.get("inwestor_promo_used")),
        "inwestor_promo_used": bool(row.get("inwestor_promo_used") or row.get("promo_used")),
        "billing_period": (row.get("billing_period") or "month"),
        "renewal_reminded_at": row.get("renewal_reminded_at"),
        "user_id": None if row.get("user_id") is None else int(row["user_id"]),
        "email": row.get("email"),
        "inserted": inserted,
    }


_USER_COLUMNS = """
    id, email, canonical_email, password_hash, created_at, accepted_terms_at, is_active,
    billing_status, paid_until, has_used_first_month_promo, inwestor_promo_used,
    email_verified_at, email_verification_sent_at
"""


def create_user(email: str, password_hash: str, accepted_terms_at) -> dict:
    from app.email_identity import canonical_email

    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            INSERT INTO users (
                email, canonical_email, password_hash, accepted_terms_at, is_active,
                billing_status, has_used_first_month_promo
            )
            VALUES (%s, %s, %s, %s, TRUE, 'free', FALSE)
            RETURNING {_USER_COLUMNS}
            """,
            (email, canonical_email(email), password_hash, accepted_terms_at),
        ).fetchone()
        conn.commit()
    return _user_dict(row)


def get_user_by_email(email: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT {_USER_COLUMNS}
            FROM users
            WHERE LOWER(email) = LOWER(%s)
            """,
            (email,),
        ).fetchone()
    if not row:
        return None
    return _user_dict(row, include_hash=True)


def get_user_by_canonical_email(email: str) -> dict | None:
    from app.email_identity import canonical_email

    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT {_USER_COLUMNS}
            FROM users
            WHERE canonical_email = %s
            """,
            (canonical_email(email),),
        ).fetchone()
    if not row:
        return None
    return _user_dict(row, include_hash=True)


def get_user_by_id(user_id: int) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT {_USER_COLUMNS}
            FROM users
            WHERE id = %s
            """,
            (user_id,),
        ).fetchone()
    if not row:
        return None
    return _user_dict(row, include_hash=True)


def update_user_password(user_id: int, password_hash: str) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE users
            SET password_hash = %s
            WHERE id = %s
            """,
            (password_hash, user_id),
        )
        conn.commit()


def create_session(user_id: int, token_hash: str, expires_at) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO user_sessions (token_hash, user_id, expires_at)
            VALUES (%s, %s, %s)
            """,
            (token_hash, user_id, expires_at),
        )
        conn.commit()


def get_session_user(token_hash: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
                u.id, u.email, u.canonical_email, u.password_hash, u.created_at, u.accepted_terms_at, u.is_active,
                u.billing_status, u.paid_until, u.has_used_first_month_promo,
                u.inwestor_promo_used, u.email_verified_at, u.email_verification_sent_at, s.expires_at
            FROM user_sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = %s
            """,
            (token_hash,),
        ).fetchone()
    if not row:
        return None
    if not row["is_active"]:
        return None
    expires_at = row["expires_at"]
    if expires_at is not None:
        from datetime import datetime, timezone

        current = datetime.now(timezone.utc)
        aware = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if aware <= current:
            delete_session(token_hash)
            return None
    return _user_dict(row)


def delete_session(token_hash: str) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute("DELETE FROM user_sessions WHERE token_hash = %s", (token_hash,))
        conn.commit()


def delete_user_sessions(user_id: int) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute("DELETE FROM user_sessions WHERE user_id = %s", (user_id,))
        conn.commit()


def create_password_reset_token(user_id: int, token_hash: str, expires_at) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE password_reset_tokens
            SET expires_at = NOW()
            WHERE user_id = %s
              AND used_at IS NULL
              AND expires_at > NOW()
            """,
            (user_id,),
        )
        conn.execute(
            """
            INSERT INTO password_reset_tokens (token_hash, user_id, expires_at)
            VALUES (%s, %s, %s)
            """,
            (token_hash, user_id, expires_at),
        )
        conn.commit()


def get_password_reset_token(token_hash: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT token_hash, user_id, expires_at, used_at, created_at
            FROM password_reset_tokens
            WHERE token_hash = %s
            """,
            (token_hash,),
        ).fetchone()
    if not row:
        return None
    return dict(row)


def mark_password_reset_used(token_hash: str, used_at) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE password_reset_tokens
            SET used_at = %s
            WHERE token_hash = %s
            """,
            (used_at, token_hash),
        )
        conn.commit()


def _user_dict(row: dict, *, include_hash: bool = False) -> dict:
    paid_until = row.get("paid_until")
    item = {
        "id": int(row["id"]),
        "email": row["email"],
        "created_at": row["created_at"].isoformat() if row.get("created_at") is not None else None,
        "accepted_terms_at": (
            row["accepted_terms_at"].isoformat() if row.get("accepted_terms_at") is not None else None
        ),
        "is_active": bool(row.get("is_active", True)),
        "canonical_email": row.get("canonical_email"),
        "email_verified_at": (
            row["email_verified_at"].isoformat() if row.get("email_verified_at") is not None else None
        ),
        "email_verification_sent_at": (
            row["email_verification_sent_at"].isoformat()
            if row.get("email_verification_sent_at") is not None
            else None
        ),
        "email_verified": row.get("email_verified_at") is not None,
        "billing_status": (row.get("billing_status") or "free").strip() or "free",
        "paid_until": paid_until,
        "has_used_first_month_promo": bool(
            row.get("has_used_first_month_promo") or row.get("inwestor_promo_used")
        ),
        "inwestor_promo_used": bool(row.get("inwestor_promo_used") or row.get("has_used_first_month_promo")),
    }
    if include_hash:
        item["password_hash"] = row.get("password_hash")
    return item


_PAYMENT_COLUMNS = """
    external_id, user_id, paynow_payment_id, amount_grosze, currency,
    is_first_month_promo, status, credited_at, created_at, updated_at,
    product_code, period_days, teryt, invoice_company, invoice_nip,
    invoice_company_name, invoice_name, invoice_address, invoice_email,
    invoiced_at, invoice_hook_at
"""


def insert_paynow_payment(
    *,
    external_id: str,
    user_id: int,
    amount_grosze: int,
    is_first_month_promo: bool,
    status: str = "NEW",
    product_code: str | None = None,
    period_days: int | None = None,
    teryt: str | None = None,
    invoice: dict | None = None,
) -> dict:
    ensure_db()
    invoice = invoice or {}
    with connect() as conn:
        row = conn.execute(
            f"""
            INSERT INTO paynow_payments (
                external_id, user_id, amount_grosze, currency,
                is_first_month_promo, status, product_code, period_days, teryt,
                invoice_company, invoice_nip, invoice_company_name,
                invoice_name, invoice_address, invoice_email
            )
            VALUES (%s, %s, %s, 'PLN', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING {_PAYMENT_COLUMNS}
            """,
            (
                external_id,
                user_id,
                amount_grosze,
                is_first_month_promo,
                status,
                product_code,
                period_days,
                teryt,
                bool(invoice.get("company")),
                invoice.get("nip"),
                invoice.get("company_name"),
                invoice.get("name"),
                invoice.get("address"),
                invoice.get("email"),
            ),
        ).fetchone()
        conn.commit()
    return _payment_dict(row)


def mark_paynow_payment_created(external_id: str, paynow_payment_id: str, status: str) -> dict:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            UPDATE paynow_payments
            SET paynow_payment_id = %s,
                status = %s,
                updated_at = NOW()
            WHERE external_id = %s
            RETURNING {_PAYMENT_COLUMNS}
            """,
            (paynow_payment_id, status, external_id),
        ).fetchone()
        conn.commit()
    if not row:
        raise RuntimeError("Nie znaleziono płatności.")
    return _payment_dict(row)


def mark_paynow_payment_error(external_id: str) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE paynow_payments
            SET status = 'ERROR', updated_at = NOW()
            WHERE external_id = %s AND credited_at IS NULL AND status <> 'CONFIRMED'
            """,
            (external_id,),
        )
        conn.commit()


def get_paynow_payment(external_id: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT {_PAYMENT_COLUMNS}
            FROM paynow_payments
            WHERE external_id = %s
            """,
            (external_id,),
        ).fetchone()
    if not row:
        return None
    return _payment_dict(row)


def get_paynow_payment_by_paynow_id(paynow_payment_id: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT {_PAYMENT_COLUMNS}
            FROM paynow_payments
            WHERE paynow_payment_id = %s
            """,
            (paynow_payment_id,),
        ).fetchone()
    if not row:
        return None
    return _payment_dict(row)


def list_paynow_payments_for_user(user_id: int, limit: int = 20) -> list[dict]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT {_PAYMENT_COLUMNS}
            FROM paynow_payments
            WHERE user_id = %s
            ORDER BY created_at DESC, external_id DESC
            LIMIT %s
            """,
            (user_id, limit),
        ).fetchall()
    return [_payment_dict(row) for row in rows]


def update_paynow_payment_status(
    external_id: str,
    status: str,
    *,
    paynow_payment_id: str | None = None,
) -> dict | None:
    """Aktualizuje status. CONFIRMED nie jest nadpisywany późniejszym, słabszym statusem."""
    ensure_db()
    with connect() as conn:
        current = conn.execute(
            f"""
            SELECT {_PAYMENT_COLUMNS}
            FROM paynow_payments
            WHERE external_id = %s
            FOR UPDATE
            """,
            (external_id,),
        ).fetchone()
        if not current:
            conn.rollback()
            return None
        current_status = (current.get("status") or "").upper()
        next_status = (status or "").upper()
        if current_status == "CONFIRMED" and next_status != "CONFIRMED":
            conn.commit()
            return _payment_dict(current)
        row = conn.execute(
            f"""
            UPDATE paynow_payments
            SET status = %s,
                paynow_payment_id = COALESCE(%s, paynow_payment_id),
                updated_at = NOW()
            WHERE external_id = %s
            RETURNING {_PAYMENT_COLUMNS}
            """,
            (next_status, paynow_payment_id, external_id),
        ).fetchone()
        conn.commit()
    return _payment_dict(row) if row else None


def credit_confirmed_paynow_payment(external_id: str, period_days: int = 30) -> dict | None:
    """Atomowo księguje CONFIRMED. None, gdy płatność już została zaksięgowana."""
    from app.plans import product_by_code

    ensure_db()
    with connect() as conn:
        payment = conn.execute(
            f"""
            SELECT {_PAYMENT_COLUMNS}
            FROM paynow_payments
            WHERE external_id = %s
            FOR UPDATE
            """,
            (external_id,),
        ).fetchone()
        if not payment:
            conn.rollback()
            return None
        if payment.get("credited_at") is not None:
            conn.commit()
            user = conn.execute(
                f"SELECT {_USER_COLUMNS} FROM users WHERE id = %s",
                (payment["user_id"],),
            ).fetchone()
            result = {
                "credited": False,
                "payment": _payment_dict(payment),
                "user": _user_dict(user) if user else None,
            }
            return result
        user = conn.execute(
            f"""
            SELECT {_USER_COLUMNS}
            FROM users
            WHERE id = %s
            FOR UPDATE
            """,
            (payment["user_id"],),
        ).fetchone()
        if not user:
            conn.rollback()
            return None
        product = product_by_code(payment.get("product_code")) or {}
        kind = product.get("kind") or "subscription"
        promo = bool(payment.get("is_first_month_promo") or product.get("promo"))
        days = int(payment.get("period_days") or product.get("period_days") or period_days or 30)
        plan_code = product.get("plan_code") or "inwestor"
        billing_period = "year" if days >= 360 else "month"
        if kind == "report":
            updated_user = user
        else:
            updated_user = conn.execute(
                f"""
                UPDATE users
                SET paid_until = GREATEST(NOW(), COALESCE(paid_until, NOW())) + (%s * INTERVAL '1 day'),
                    billing_status = 'active',
                    has_used_first_month_promo = CASE
                        WHEN %s THEN TRUE
                        ELSE COALESCE(has_used_first_month_promo, FALSE)
                    END,
                    inwestor_promo_used = CASE
                        WHEN %s THEN TRUE
                        ELSE COALESCE(inwestor_promo_used, FALSE)
                    END
                WHERE id = %s
                RETURNING {_USER_COLUMNS}
                """,
                (days, promo, promo, payment["user_id"]),
            ).fetchone()
        credited = conn.execute(
            f"""
            UPDATE paynow_payments
            SET status = 'CONFIRMED',
                credited_at = NOW(),
                updated_at = NOW()
            WHERE external_id = %s AND credited_at IS NULL
            RETURNING {_PAYMENT_COLUMNS}
            """,
            (external_id,),
        ).fetchone()
        subscriber = conn.execute(
            """
            SELECT id, paid_started_at
            FROM subscribers
            WHERE user_id = %s OR LOWER(email) = LOWER(%s)
            ORDER BY CASE WHEN user_id = %s THEN 0 ELSE 1 END, id
            LIMIT 1
            FOR UPDATE
            """,
            (payment["user_id"], user["email"], payment["user_id"]),
        ).fetchone()
        if subscriber and kind != "report":
            conn.execute(
                """
                UPDATE subscribers
                SET plan_code = %s,
                    paid_started_at = COALESCE(paid_started_at, NOW()),
                    paid_ends_at = %s,
                    promo_used = CASE WHEN %s THEN TRUE ELSE COALESCE(promo_used, FALSE) END,
                    inwestor_promo_used = CASE WHEN %s THEN TRUE ELSE COALESCE(inwestor_promo_used, FALSE) END,
                    billing_period = %s,
                    renewal_reminded_at = NULL,
                    user_id = COALESCE(user_id, %s),
                    updated_at = NOW()
                WHERE id = %s
                """,
                (
                    plan_code,
                    updated_user["paid_until"],
                    promo or bool(updated_user.get("has_used_first_month_promo")),
                    promo or bool(updated_user.get("inwestor_promo_used")),
                    billing_period,
                    payment["user_id"],
                    subscriber["id"],
                ),
            )
        conn.commit()
    if not credited:
        return {
            "credited": False,
            "payment": get_paynow_payment(external_id),
            "user": get_user_by_id(payment["user_id"]),
        }
    return {
        "credited": True,
        "payment": _payment_dict(credited),
        "user": _user_dict(updated_user),
        "subscriber_id": None if not subscriber else int(subscriber["id"]),
        "kind": kind,
    }


def refresh_user_billing_status(user_id: int, *, trial_active: bool) -> dict | None:
    ensure_db()
    with connect() as conn:
        user = conn.execute(
            f"SELECT {_USER_COLUMNS} FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
        if not user:
            return None
        paid_until = user.get("paid_until")
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        if paid_until is not None:
            aware = paid_until if paid_until.tzinfo else paid_until.replace(tzinfo=timezone.utc)
            status = "active" if aware > now else "expired"
        elif trial_active:
            status = "trial"
        else:
            status = "expired"
        if (user.get("billing_status") or "") != status:
            user = conn.execute(
                f"""
                UPDATE users
                SET billing_status = %s
                WHERE id = %s
                RETURNING {_USER_COLUMNS}
                """,
                (status, user_id),
            ).fetchone()
            conn.commit()
        else:
            conn.commit()
    return _user_dict(user) if user else None


def get_tender_detail_cache(url: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT url, content_hash, last_modified, extracted, fetched_at
            FROM tender_detail_cache
            WHERE url = %s
            """,
            (url,),
        ).fetchone()
    if not row:
        return None
    extracted = row["extracted"]
    if isinstance(extracted, str):
        import json
        extracted = json.loads(extracted)
    return {
        "url": row["url"],
        "content_hash": row["content_hash"],
        "last_modified": row["last_modified"],
        "extracted": extracted,
    }


def save_tender_detail_cache(url: str, content_hash: str, extracted: dict, last_modified: str | None = None) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO tender_detail_cache (url, content_hash, last_modified, extracted, fetched_at)
            VALUES (%s, %s, %s, %s, NOW())
            ON CONFLICT (url) DO UPDATE SET
                content_hash = EXCLUDED.content_hash,
                last_modified = EXCLUDED.last_modified,
                extracted = EXCLUDED.extracted,
                fetched_at = NOW()
            """,
            (url, content_hash, last_modified, Json(extracted)),
        )
        conn.commit()


def upsert_market_listing(item: dict) -> dict:
    """Zapisuje ogłoszenie z rynku. Ten sam URL źródła aktualizuje last_seen, nie tworzy drugiej pozycji."""
    ensure_db()
    source_id = item["source_id"]
    source_url = item["source_url"]
    with connect() as conn:
        existing = conn.execute(
            """
            SELECT id, canonical_id, is_canonical, first_seen_at
            FROM market_listings
            WHERE source_id = %s AND source_url = %s
            """,
            (source_id, source_url),
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE market_listings SET
                    source_name = %(source_name)s,
                    catalog_url = %(catalog_url)s,
                    external_id = %(external_id)s,
                    title = %(title)s,
                    price_pln = %(price_pln)s,
                    area_m2 = %(area_m2)s,
                    price_per_m2 = %(price_per_m2)s,
                    location_text = %(location_text)s,
                    gmina = %(gmina)s,
                    powiat = %(powiat)s,
                    wojewodztwo = %(wojewodztwo)s,
                    teryt = %(teryt)s,
                    listed_at = %(listed_at)s,
                    last_seen_at = NOW(),
                    rcn_median_per_m2 = %(rcn_median_per_m2)s,
                    discount_pct = %(discount_pct)s,
                    comparable = %(comparable)s,
                    rcn_note = %(rcn_note)s,
                    sanity_ok = %(sanity_ok)s,
                    dedupe_key = %(dedupe_key)s
                WHERE id = %(id)s
                """,
                {**_market_params(item), "id": existing["id"]},
            )
            conn.commit()
            saved = dict(item)
            saved["id"] = existing["id"]
            saved["canonical_id"] = existing["canonical_id"] or existing["id"]
            saved["is_canonical"] = bool(existing["is_canonical"])
            saved["inserted"] = False
            saved["first_seen_at"] = existing["first_seen_at"].isoformat()
            return saved
        canonical = conn.execute(
            """
            SELECT id FROM market_listings
            WHERE dedupe_key = %s AND is_canonical = TRUE
            ORDER BY id
            LIMIT 1
            """,
            (item.get("dedupe_key"),),
        ).fetchone()
        row = conn.execute(
            """
            INSERT INTO market_listings (
                source_id, source_name, source_url, catalog_url, external_id, title,
                price_pln, area_m2, price_per_m2, location_text, gmina, powiat, wojewodztwo,
                teryt, listed_at, rcn_median_per_m2, discount_pct, comparable, rcn_note,
                sanity_ok, dedupe_key, canonical_id, is_canonical
            )
            VALUES (
                %(source_id)s, %(source_name)s, %(source_url)s, %(catalog_url)s, %(external_id)s, %(title)s,
                %(price_pln)s, %(area_m2)s, %(price_per_m2)s, %(location_text)s, %(gmina)s, %(powiat)s, %(wojewodztwo)s,
                %(teryt)s, %(listed_at)s, %(rcn_median_per_m2)s, %(discount_pct)s, %(comparable)s, %(rcn_note)s,
                %(sanity_ok)s, %(dedupe_key)s, %(canonical_id)s, %(is_canonical)s
            )
            RETURNING id, first_seen_at, last_seen_at
            """,
            {
                **_market_params(item),
                "canonical_id": None if canonical is None else canonical["id"],
                "is_canonical": canonical is None,
            },
        ).fetchone()
        listing_id = row["id"]
        if canonical is None:
            conn.execute(
                "UPDATE market_listings SET canonical_id = %s WHERE id = %s",
                (listing_id, listing_id),
            )
            canonical_id = listing_id
            is_canonical = True
        else:
            canonical_id = canonical["id"]
            is_canonical = False
        conn.commit()
    saved = dict(item)
    saved["id"] = listing_id
    saved["canonical_id"] = canonical_id
    saved["is_canonical"] = is_canonical
    saved["inserted"] = True
    saved["first_seen_at"] = row["first_seen_at"].isoformat()
    saved["last_seen_at"] = row["last_seen_at"].isoformat()
    return saved


def rebuild_market_canonical() -> None:
    """Po zmianie klucza scala ponownie te same oferty z różnych źródeł."""
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, dedupe_key FROM market_listings ORDER BY id"
        ).fetchall()
        first: dict[str, int] = {}
        for row in rows:
            key = row["dedupe_key"] or f"id:{row['id']}"
            if key not in first:
                first[key] = row["id"]
                conn.execute(
                    "UPDATE market_listings SET is_canonical = TRUE, canonical_id = %s WHERE id = %s",
                    (row["id"], row["id"]),
                )
            else:
                conn.execute(
                    "UPDATE market_listings SET is_canonical = FALSE, canonical_id = %s WHERE id = %s",
                    (first[key], row["id"]),
                )
        conn.commit()


def list_market_listings(
    *,
    canonical_only: bool = True,
    gmina: str | None = None,
    powiat: str | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    min_area: float | None = None,
    max_area: float | None = None,
    only_opportunities: bool = False,
    min_discount: float | None = None,
    limit: int = 200,
) -> list[dict]:
    ensure_db()
    clauses = ["TRUE"]
    params: dict[str, Any] = {"limit": limit}
    if canonical_only:
        clauses.append("is_canonical = TRUE")
    if gmina:
        clauses.append("LOWER(COALESCE(gmina, '')) LIKE %(gmina)s")
        params["gmina"] = f"%{gmina.strip().lower()}%"
    if powiat:
        clauses.append(
            "(LOWER(COALESCE(powiat, '')) LIKE %(powiat)s OR LOWER(COALESCE(location_text, '')) LIKE %(powiat)s OR LOWER(COALESCE(title, '')) LIKE %(powiat)s)"
        )
        params["powiat"] = f"%{powiat.strip().lower()}%"
    if min_price is not None:
        clauses.append("price_pln IS NOT NULL AND price_pln >= %(min_price)s")
        params["min_price"] = min_price
    if max_price is not None:
        clauses.append("price_pln IS NOT NULL AND price_pln <= %(max_price)s")
        params["max_price"] = max_price
    if min_area is not None:
        clauses.append("area_m2 IS NOT NULL AND area_m2 >= %(min_area)s")
        params["min_area"] = min_area
    if max_area is not None:
        clauses.append("area_m2 IS NOT NULL AND area_m2 <= %(max_area)s")
        params["max_area"] = max_area
    if only_opportunities:
        if min_discount is None:
            clauses.append("discount_pct IS NOT NULL AND comparable = TRUE")
        else:
            clauses.append("discount_pct IS NOT NULL AND comparable = TRUE AND discount_pct >= %(min_discount)s")
            params["min_discount"] = min_discount
    query = f"""
        SELECT *
        FROM market_listings
        WHERE {" AND ".join(clauses)}
        ORDER BY COALESCE(listed_at, first_seen_at::date) DESC, id DESC
        LIMIT %(limit)s
    """
    with connect() as conn:
        rows = conn.execute(query, params).fetchall()
    return [_market_row(row) for row in rows]


def get_market_listing(listing_id: int) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute("SELECT * FROM market_listings WHERE id = %s", (listing_id,)).fetchone()
    return None if row is None else _market_row(row)


def get_market_watch(subscriber_id: int) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT subscriber_id, auto_alerts, tender_alerts, areas, min_price_pln, max_price_pln,
                   min_area_m2, max_area_m2, updated_at
            FROM market_watch
            WHERE subscriber_id = %s
            """,
            (subscriber_id,),
        ).fetchone()
    if not row:
        return None
    areas = row["areas"]
    if isinstance(areas, str):
        import json
        areas = json.loads(areas)
    return {
        "subscriber_id": row["subscriber_id"],
        "auto_alerts": bool(row["auto_alerts"]),
        "tender_alerts": True if row.get("tender_alerts") is None else bool(row.get("tender_alerts")),
        "areas": list(areas or []),
        "min_price_pln": _num(row["min_price_pln"]),
        "max_price_pln": _num(row["max_price_pln"]),
        "min_area_m2": _num(row["min_area_m2"]),
        "max_area_m2": _num(row["max_area_m2"]),
        "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
    }


def save_market_watch(subscriber_id: int, watch: dict) -> dict:
    ensure_db()
    areas = watch.get("areas") or []
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO market_watch (
                subscriber_id, auto_alerts, tender_alerts, areas, min_price_pln, max_price_pln,
                min_area_m2, max_area_m2, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (subscriber_id) DO UPDATE SET
                auto_alerts = EXCLUDED.auto_alerts,
                tender_alerts = EXCLUDED.tender_alerts,
                areas = EXCLUDED.areas,
                min_price_pln = EXCLUDED.min_price_pln,
                max_price_pln = EXCLUDED.max_price_pln,
                min_area_m2 = EXCLUDED.min_area_m2,
                max_area_m2 = EXCLUDED.max_area_m2,
                updated_at = NOW()
            """,
            (
                subscriber_id,
                bool(watch.get("auto_alerts", True)),
                bool(watch.get("tender_alerts", True)),
                Json(areas),
                watch.get("min_price_pln"),
                watch.get("max_price_pln"),
                watch.get("min_area_m2"),
                watch.get("max_area_m2"),
            ),
        )
        conn.commit()
    saved = get_market_watch(subscriber_id)
    return saved or watch


def list_market_alert_candidates() -> list[dict]:
    """Abonenci z aktywnym planem. Telegram i e-mail są opcjonalnymi kanałami."""
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT
                s.id, s.email, s.discount_threshold_pct, s.telegram_chat_id, s.area_label,
                s.plan_code, s.trial_started_at, s.trial_ends_at, s.paid_started_at, s.paid_ends_at,
                s.promo_used, s.inwestor_promo_used, s.billing_period,
                w.auto_alerts, w.tender_alerts, w.areas, w.min_price_pln, w.max_price_pln, w.min_area_m2, w.max_area_m2
            FROM subscribers s
            LEFT JOIN market_watch w ON w.subscriber_id = s.id
            WHERE (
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
            """
        ).fetchall()
    result = []
    for row in rows:
        areas = row.get("areas")
        if isinstance(areas, str):
            import json
            areas = json.loads(areas)
        auto_alerts = True if row.get("auto_alerts") is None else bool(row.get("auto_alerts"))
        tender_alerts = True if row.get("tender_alerts") is None else bool(row.get("tender_alerts"))
        result.append(
            {
                "id": row["id"],
                "email": row.get("email"),
                "discount_threshold_pct": _num(row["discount_threshold_pct"]),
                "telegram_chat_id": None if row["telegram_chat_id"] is None else int(row["telegram_chat_id"]),
                "area_label": row.get("area_label"),
                "area": row.get("area_label"),
                "plan_code": row.get("plan_code") or "trial",
                "trial_started_at": row.get("trial_started_at"),
                "trial_ends_at": row.get("trial_ends_at"),
                "paid_started_at": row.get("paid_started_at"),
                "paid_ends_at": row.get("paid_ends_at"),
                "promo_used": bool(row.get("promo_used") or row.get("inwestor_promo_used")),
                "inwestor_promo_used": bool(row.get("inwestor_promo_used") or row.get("promo_used")),
                "billing_period": row.get("billing_period") or "month",
                "auto_alerts": auto_alerts,
                "tender_alerts": tender_alerts,
                "watch": {
                    "auto_alerts": auto_alerts,
                    "tender_alerts": tender_alerts,
                    "areas": list(areas or []),
                    "min_price_pln": _num(row.get("min_price_pln")),
                    "max_price_pln": _num(row.get("max_price_pln")),
                    "min_area_m2": _num(row.get("min_area_m2")),
                    "max_area_m2": _num(row.get("max_area_m2")),
                },
            }
        )
    return result


def claim_market_alert(subscriber_id: int, listing_id: int, canonical_id: int) -> int | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO market_listing_alerts (subscriber_id, listing_id, canonical_id)
            VALUES (%s, %s, %s)
            ON CONFLICT (subscriber_id, canonical_id) DO NOTHING
            RETURNING id
            """,
            (subscriber_id, listing_id, canonical_id),
        ).fetchone()
        conn.commit()
    return None if row is None else int(row["id"])


def mark_market_alert_sent(claim_id: int, *, telegram_sent: bool, email_sent: bool) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE market_listing_alerts
            SET sent_at = NOW(), telegram_sent = %s, email_sent = %s
            WHERE id = %s
            """,
            (telegram_sent, email_sent, claim_id),
        )
        conn.commit()


def release_market_alert(claim_id: int) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            "DELETE FROM market_listing_alerts WHERE id = %s AND sent_at IS NULL",
            (claim_id,),
        )
        conn.commit()


def claim_tender_alert(subscriber_id: int, tender_key: str) -> int | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO tender_alert_deliveries (subscriber_id, tender_key)
            VALUES (%s, %s)
            ON CONFLICT (subscriber_id, tender_key) DO NOTHING
            RETURNING id
            """,
            (subscriber_id, tender_key),
        ).fetchone()
        conn.commit()
    return None if row is None else int(row["id"])


def mark_tender_alert_sent(claim_id: int, *, telegram: bool, email: bool) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE tender_alert_deliveries
            SET telegram_sent_at = CASE WHEN %s THEN NOW() ELSE telegram_sent_at END,
                email_sent_at = CASE WHEN %s THEN NOW() ELSE email_sent_at END
            WHERE id = %s
            """,
            (telegram, email, claim_id),
        )
        conn.commit()


def release_tender_alert(claim_id: int) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            DELETE FROM tender_alert_deliveries
            WHERE id = %s
              AND telegram_sent_at IS NULL
              AND email_sent_at IS NULL
            """,
            (claim_id,),
        )
        conn.commit()


def get_market_fetch_cache(url: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT url, content_hash, body, fetched_at FROM market_fetch_cache WHERE url = %s",
            (url,),
        ).fetchone()
    if not row:
        return None
    return dict(row)


def save_market_fetch_cache(url: str, content_hash: str, body: str) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO market_fetch_cache (url, content_hash, body, fetched_at)
            VALUES (%s, %s, %s, NOW())
            ON CONFLICT (url) DO UPDATE SET
                content_hash = EXCLUDED.content_hash,
                body = EXCLUDED.body,
                fetched_at = NOW()
            """,
            (url, content_hash, body),
        )
        conn.commit()


def _market_params(item: dict) -> dict:
    listed = item.get("listed_at")
    return {
        "source_id": item.get("source_id"),
        "source_name": item.get("source_name"),
        "source_url": item.get("source_url"),
        "catalog_url": item.get("catalog_url"),
        "external_id": item.get("external_id"),
        "title": item.get("title"),
        "price_pln": item.get("price_pln"),
        "area_m2": item.get("area_m2"),
        "price_per_m2": item.get("price_per_m2"),
        "location_text": item.get("location_text"),
        "gmina": item.get("gmina"),
        "powiat": item.get("powiat"),
        "wojewodztwo": item.get("wojewodztwo"),
        "teryt": item.get("teryt"),
        "listed_at": listed,
        "rcn_median_per_m2": item.get("rcn_median_per_m2"),
        "discount_pct": item.get("discount_pct"),
        "comparable": bool(item.get("comparable")),
        "rcn_note": item.get("rcn_note"),
        "sanity_ok": bool(item.get("sanity_ok", True)),
        "dedupe_key": item.get("dedupe_key") or "",
    }


def _market_row(row: dict) -> dict:
    item = dict(row)
    for key in (
        "price_pln",
        "area_m2",
        "price_per_m2",
        "rcn_median_per_m2",
        "discount_pct",
    ):
        if item.get(key) is not None:
            item[key] = float(item[key])
    for key in ("first_seen_at", "last_seen_at"):
        if item.get(key) is not None:
            item[key] = item[key].isoformat()
    if item.get("listed_at") is not None:
        item["listed_at"] = item["listed_at"].isoformat()
    item["comparable"] = bool(item.get("comparable"))
    item["sanity_ok"] = bool(item.get("sanity_ok"))
    item["is_canonical"] = bool(item.get("is_canonical"))
    item["is_opportunity"] = False
    return item


def _payment_dict(row: dict) -> dict:
    created = row.get("created_at")
    updated = row.get("updated_at")
    credited = row.get("credited_at")
    return {
        "external_id": row["external_id"],
        "user_id": int(row["user_id"]),
        "paynow_payment_id": row.get("paynow_payment_id"),
        "amount_grosze": int(row["amount_grosze"]),
        "amount_pln": int(row["amount_grosze"]) // 100,
        "currency": row.get("currency") or "PLN",
        "is_first_month_promo": bool(row.get("is_first_month_promo")),
        "status": (row.get("status") or "NEW").upper(),
        "credited_at": credited.isoformat() if credited is not None else None,
        "created_at": created.isoformat() if created is not None else None,
        "updated_at": updated.isoformat() if updated is not None else None,
        "product_code": row.get("product_code"),
        "period_days": None if row.get("period_days") is None else int(row["period_days"]),
        "teryt": row.get("teryt"),
        "invoice_company": bool(row.get("invoice_company")),
        "invoice_nip": row.get("invoice_nip"),
        "invoice_company_name": row.get("invoice_company_name"),
        "invoice_name": row.get("invoice_name"),
        "invoice_address": row.get("invoice_address"),
        "invoice_email": row.get("invoice_email"),
        "invoiced_at": row["invoiced_at"].isoformat() if row.get("invoiced_at") is not None else None,
        "invoice_hook_at": (
            row["invoice_hook_at"].isoformat() if row.get("invoice_hook_at") is not None else None
        ),
    }


def analysis_year_month(now=None) -> str:
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    current = now or datetime.now(timezone.utc)
    if getattr(current, "tzinfo", None) is None:
        current = current.replace(tzinfo=timezone.utc)
    local = current.astimezone(ZoneInfo("Europe/Warsaw"))
    return f"{local.year:04d}-{local.month:02d}"


def count_parcel_analyses(subscriber_id: int, year_month: str | None = None) -> int:
    ensure_db()
    month = year_month or analysis_year_month()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM parcel_analysis_usage
            WHERE subscriber_id = %s AND year_month = %s
            """,
            (subscriber_id, month),
        ).fetchone()
    return int(row["n"] if row else 0)


def parcel_analysis_already_counted(subscriber_id: int, teryt: str, year_month: str | None = None) -> bool:
    ensure_db()
    month = year_month or analysis_year_month()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM parcel_analysis_usage
            WHERE subscriber_id = %s AND teryt = %s AND year_month = %s
            """,
            (subscriber_id, teryt, month),
        ).fetchone()
    return bool(row)


def record_parcel_analysis(subscriber_id: int, teryt: str, year_month: str | None = None) -> None:
    ensure_db()
    month = year_month or analysis_year_month()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO parcel_analysis_usage (subscriber_id, teryt, year_month)
            VALUES (%s, %s, %s)
            ON CONFLICT (subscriber_id, teryt, year_month) DO NOTHING
            """,
            (subscriber_id, teryt, month),
        )
        conn.commit()


def list_watched_gminy(subscriber_id: int) -> list[str]:
    ensure_db()
    names: list[str] = []
    with connect() as conn:
        watches = conn.execute(
            """
            SELECT DISTINCT gmina_teryt
            FROM plan_watches
            WHERE subscriber_id = %s AND gmina_teryt IS NOT NULL AND BTRIM(gmina_teryt) <> ''
            """,
            (subscriber_id,),
        ).fetchall()
        market = conn.execute(
            "SELECT areas FROM market_watch WHERE subscriber_id = %s",
            (subscriber_id,),
        ).fetchone()
    for row in watches:
        names.append(str(row["gmina_teryt"]))
    areas = (market or {}).get("areas") or []
    if isinstance(areas, str):
        import json
        areas = json.loads(areas)
    for area in areas:
        text = str(area or "").strip()
        if text:
            names.append(text.lower())
    unique = []
    seen = set()
    for item in names:
        key = item.strip().lower()
        if key and key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def save_parcel_report(
    *,
    user_id: int,
    subscriber_id: int | None,
    teryt: str,
    pdf: bytes,
    payment_external_id: str | None = None,
) -> dict:
    ensure_db()
    with connect() as conn:
        if payment_external_id:
            existing = conn.execute(
                """
                SELECT id, user_id, subscriber_id, teryt, payment_external_id, created_at
                FROM parcel_reports
                WHERE payment_external_id = %s
                """,
                (payment_external_id,),
            ).fetchone()
            if existing:
                conn.commit()
                return _report_dict(existing)
        row = conn.execute(
            """
            INSERT INTO parcel_reports (user_id, subscriber_id, teryt, payment_external_id, pdf)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, user_id, subscriber_id, teryt, payment_external_id, created_at
            """,
            (user_id, subscriber_id, teryt, payment_external_id, pdf),
        ).fetchone()
        conn.commit()
    return _report_dict(row)


def list_parcel_reports(user_id: int) -> list[dict]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, user_id, subscriber_id, teryt, payment_external_id, created_at
            FROM parcel_reports
            WHERE user_id = %s
            ORDER BY created_at DESC, id DESC
            """,
            (user_id,),
        ).fetchall()
    return [_report_dict(row) for row in rows]


def get_parcel_report(report_id: int, user_id: int) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id, user_id, subscriber_id, teryt, payment_external_id, pdf, created_at
            FROM parcel_reports
            WHERE id = %s AND user_id = %s
            """,
            (report_id, user_id),
        ).fetchone()
    if not row:
        return None
    item = _report_dict(row)
    item["pdf"] = bytes(row["pdf"]) if row.get("pdf") is not None else b""
    return item


def mark_invoice_hook_called(external_id: str) -> bool:
    """True, gdy hak faktury został zapisany po raz pierwszy."""
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE paynow_payments
            SET invoice_hook_at = NOW(), updated_at = NOW()
            WHERE external_id = %s AND invoice_hook_at IS NULL AND credited_at IS NOT NULL
            RETURNING external_id
            """,
            (external_id,),
        ).fetchone()
        conn.commit()
    return bool(row)


def list_renewal_candidates(within_days: int = 3) -> list[dict]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT {_SUBSCRIBER_COLUMNS}
            FROM subscribers
            WHERE paid_ends_at IS NOT NULL
              AND paid_ends_at > NOW()
              AND paid_ends_at <= NOW() + (%s * INTERVAL '1 day')
              AND renewal_reminded_at IS NULL
              AND plan_code IN ('start', 'inwestor', 'pro')
            ORDER BY paid_ends_at, id
            """,
            (within_days,),
        ).fetchall()
    return [_subscriber_dict(row, inserted=False) for row in rows]


def mark_renewal_reminded(subscriber_id: int) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE subscribers
            SET renewal_reminded_at = NOW(), updated_at = NOW()
            WHERE id = %s
            """,
            (subscriber_id,),
        )
        conn.commit()


def _report_dict(row: dict) -> dict:
    created = row.get("created_at")
    return {
        "id": int(row["id"]),
        "user_id": int(row["user_id"]),
        "subscriber_id": None if row.get("subscriber_id") is None else int(row["subscriber_id"]),
        "teryt": row["teryt"],
        "payment_external_id": row.get("payment_external_id"),
        "created_at": created.isoformat() if created is not None else None,
    }


_INVOICE_COLUMNS = """
    id, payment_external_id, user_id, fakturownia_id, number, view_url, pdf_url, token,
    status, email_status, amount_grosze, product_code, paid_on, last_error, attempts,
    issued_at, sent_at, created_at, updated_at
"""


def enqueue_invoice(
    *,
    payment_external_id: str,
    user_id: int,
    amount_grosze: int,
    product_code: str | None,
    paid_on,
) -> dict:
    """Zapisuje oczekującą fakturę. Druga próba dla tej samej płatności nic nie tworzy."""
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            INSERT INTO invoices (
                payment_external_id, user_id, amount_grosze, product_code, paid_on, status
            )
            VALUES (%s, %s, %s, %s, %s, 'pending')
            ON CONFLICT (payment_external_id) DO UPDATE SET
                updated_at = invoices.updated_at
            RETURNING {_INVOICE_COLUMNS}
            """,
            (payment_external_id, user_id, amount_grosze, product_code, paid_on),
        ).fetchone()
        conn.commit()
    return _invoice_dict(row)


def get_invoice_by_payment(payment_external_id: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT {_INVOICE_COLUMNS}
            FROM invoices
            WHERE payment_external_id = %s
            """,
            (payment_external_id,),
        ).fetchone()
    return _invoice_dict(row) if row else None


def get_invoice_for_user(payment_external_id: str, user_id: int) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT {_INVOICE_COLUMNS}
            FROM invoices
            WHERE payment_external_id = %s AND user_id = %s
            """,
            (payment_external_id, user_id),
        ).fetchone()
    return _invoice_dict(row) if row else None


def list_invoices_for_user(user_id: int, limit: int = 50) -> list[dict]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT {_INVOICE_COLUMNS}
            FROM invoices
            WHERE user_id = %s
            ORDER BY created_at DESC, id DESC
            LIMIT %s
            """,
            (user_id, limit),
        ).fetchall()
    return [_invoice_dict(row) for row in rows]


def list_invoices_to_retry(limit: int = 20) -> list[dict]:
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT {_INVOICE_COLUMNS}
            FROM invoices
            WHERE status IN ('pending', 'failed', 'skipped')
               OR (status = 'issued' AND COALESCE(email_status, '') <> 'sent')
            ORDER BY updated_at, id
            LIMIT %s
            """,
            (limit,),
        ).fetchall()
    return [_invoice_dict(row) for row in rows]


def mark_invoice_skipped(payment_external_id: str, reason: str) -> dict | None:
    return _update_invoice(
        payment_external_id,
        status="skipped",
        last_error=reason,
        bump_attempts=True,
    )


def mark_invoice_failed(payment_external_id: str, reason: str) -> dict | None:
    return _update_invoice(
        payment_external_id,
        status="failed",
        last_error=reason,
        bump_attempts=True,
    )


def mark_invoice_issued(
    payment_external_id: str,
    *,
    fakturownia_id: int,
    number: str | None,
    view_url: str | None,
    pdf_url: str | None,
    token: str | None,
) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            UPDATE invoices
            SET fakturownia_id = %s,
                number = %s,
                view_url = %s,
                pdf_url = %s,
                token = %s,
                status = CASE WHEN status = 'sent' THEN status ELSE 'issued' END,
                last_error = NULL,
                issued_at = COALESCE(issued_at, NOW()),
                attempts = attempts + 1,
                updated_at = NOW()
            WHERE payment_external_id = %s
            RETURNING {_INVOICE_COLUMNS}
            """,
            (fakturownia_id, number, view_url, pdf_url, token, payment_external_id),
        ).fetchone()
        conn.execute(
            """
            UPDATE paynow_payments
            SET invoiced_at = COALESCE(invoiced_at, NOW()), updated_at = NOW()
            WHERE external_id = %s
            """,
            (payment_external_id,),
        )
        conn.commit()
    return _invoice_dict(row) if row else None


def mark_invoice_email(payment_external_id: str, email_status: str, *, sent: bool) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            UPDATE invoices
            SET email_status = %s,
                status = CASE WHEN %s THEN 'sent' ELSE status END,
                sent_at = CASE WHEN %s THEN COALESCE(sent_at, NOW()) ELSE sent_at END,
                updated_at = NOW()
            WHERE payment_external_id = %s
            RETURNING {_INVOICE_COLUMNS}
            """,
            (email_status, sent, sent, payment_external_id),
        ).fetchone()
        conn.commit()
    return _invoice_dict(row) if row else None


def _update_invoice(
    payment_external_id: str,
    *,
    status: str,
    last_error: str | None,
    bump_attempts: bool,
) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            UPDATE invoices
            SET status = CASE
                    WHEN fakturownia_id IS NOT NULL AND status IN ('issued', 'sent') THEN status
                    ELSE %s
                END,
                last_error = %s,
                attempts = attempts + %s,
                updated_at = NOW()
            WHERE payment_external_id = %s
            RETURNING {_INVOICE_COLUMNS}
            """,
            (status, last_error, 1 if bump_attempts else 0, payment_external_id),
        ).fetchone()
        conn.commit()
    return _invoice_dict(row) if row else None


def _invoice_dict(row: dict) -> dict:
    paid_on = row.get("paid_on")
    return {
        "id": int(row["id"]),
        "payment_external_id": row["payment_external_id"],
        "user_id": int(row["user_id"]),
        "fakturownia_id": None if row.get("fakturownia_id") is None else int(row["fakturownia_id"]),
        "number": row.get("number"),
        "view_url": row.get("view_url"),
        "pdf_url": row.get("pdf_url"),
        "token": row.get("token"),
        "status": row.get("status") or "pending",
        "email_status": row.get("email_status"),
        "amount_grosze": int(row["amount_grosze"]),
        "amount_pln": int(row["amount_grosze"]) // 100,
        "product_code": row.get("product_code"),
        "paid_on": paid_on.isoformat() if hasattr(paid_on, "isoformat") else paid_on,
        "last_error": row.get("last_error"),
        "attempts": int(row.get("attempts") or 0),
        "issued_at": row["issued_at"].isoformat() if row.get("issued_at") is not None else None,
        "sent_at": row["sent_at"].isoformat() if row.get("sent_at") is not None else None,
        "created_at": row["created_at"].isoformat() if row.get("created_at") is not None else None,
        "updated_at": row["updated_at"].isoformat() if row.get("updated_at") is not None else None,
    }


def create_email_verification_token(user_id: int, token_hash: str, expires_at) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE email_verification_tokens
            SET used_at = NOW()
            WHERE user_id = %s AND used_at IS NULL
            """,
            (user_id,),
        )
        conn.execute(
            """
            INSERT INTO email_verification_tokens (token_hash, user_id, expires_at)
            VALUES (%s, %s, %s)
            """,
            (token_hash, user_id, expires_at),
        )
        conn.execute(
            """
            UPDATE users
            SET email_verification_sent_at = NOW()
            WHERE id = %s
            """,
            (user_id,),
        )
        conn.commit()


def get_email_verification_token(token_hash: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT token_hash, user_id, expires_at, used_at, created_at
            FROM email_verification_tokens
            WHERE token_hash = %s
            """,
            (token_hash,),
        ).fetchone()
    return dict(row) if row else None


def mark_email_verification_used(token_hash: str, used_at) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            UPDATE email_verification_tokens
            SET used_at = %s
            WHERE token_hash = %s AND used_at IS NULL
            """,
            (used_at, token_hash),
        )
        conn.commit()


def count_recent_verification_tokens(user_id: int, since) -> int:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM email_verification_tokens
            WHERE user_id = %s AND created_at >= %s
            """,
            (user_id, since),
        ).fetchone()
    return int(row["n"] if row else 0)


def mark_email_verified(user_id: int, verified_at) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            UPDATE users
            SET email_verified_at = COALESCE(email_verified_at, %s)
            WHERE id = %s
            RETURNING {_USER_COLUMNS}
            """,
            (verified_at, user_id),
        ).fetchone()
        conn.commit()
    return _user_dict(row) if row else None


def trial_claim_blocks(
    *,
    canonical: str,
    device_digest: str | None,
    ip_digest: str | None,
    since,
) -> str | None:
    """Zwraca powód blokady trialu albo None, gdy trial można uruchomić."""
    ensure_db()
    with connect() as conn:
        email_hit = conn.execute(
            """
            SELECT 1
            FROM trial_claims
            WHERE canonical_email = %s
            LIMIT 1
            """,
            (canonical,),
        ).fetchone()
        if email_hit:
            return "email"
        if device_digest:
            device_hit = conn.execute(
                """
                SELECT 1
                FROM trial_claims
                WHERE device_hash = %s AND claimed_at >= %s
                LIMIT 1
                """,
                (device_digest, since),
            ).fetchone()
            if device_hit:
                return "device"
        if ip_digest:
            ip_hit = conn.execute(
                """
                SELECT 1
                FROM trial_claims
                WHERE ip_hash = %s AND claimed_at >= %s
                LIMIT 1
                """,
                (ip_digest, since),
            ).fetchone()
            if ip_hit:
                return "ip"
    return None


def record_trial_claim(
    *,
    user_id: int,
    canonical: str,
    device_digest: str | None,
    ip_digest: str | None,
    claimed_at,
) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO trial_claims (user_id, canonical_email, device_hash, ip_hash, claimed_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (user_id, canonical, device_digest, ip_digest, claimed_at),
        )
        conn.commit()


def start_subscriber_trial(subscriber_id: int, started_at, ends_at) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            UPDATE subscribers
            SET trial_started_at = %s,
                trial_ends_at = %s,
                plan_code = 'trial',
                updated_at = NOW()
            WHERE id = %s
              AND trial_started_at IS NULL
            RETURNING {_SUBSCRIBER_COLUMNS}
            """,
            (started_at, ends_at, subscriber_id),
        ).fetchone()
        if row is None:
            row = conn.execute(
                f"""
                SELECT {_SUBSCRIBER_COLUMNS}
                FROM subscribers
                WHERE id = %s
                """,
                (subscriber_id,),
            ).fetchone()
        else:
            conn.execute(
                """
                UPDATE users
                SET billing_status = 'trial'
                WHERE id = (SELECT user_id FROM subscribers WHERE id = %s)
                """,
                (subscriber_id,),
            )
        conn.commit()
    if not row:
        return None
    return _subscriber_dict(row, inserted=False)
