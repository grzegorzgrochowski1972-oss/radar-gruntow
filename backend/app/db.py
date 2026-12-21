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
        conn.commit()
    _ready = True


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
    plan_code, paid_started_at, paid_ends_at, promo_used,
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
    """Zapis adresu. Pierwszy zapis ustawia okres próbny. Kolejny go nie przedłuża."""
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            INSERT INTO subscribers (
                email, discount_threshold_pct, area_label, filters,
                trial_started_at, trial_ends_at, access_token_hash,
                plan_code, promo_used
            )
            VALUES (
                %(email)s, %(threshold)s, %(area)s, %(filters)s,
                %(trial_started)s, %(trial_ends)s, %(token_hash)s,
                'trial', FALSE
            )
            ON CONFLICT (email) DO UPDATE SET
                discount_threshold_pct = EXCLUDED.discount_threshold_pct,
                area_label = EXCLUDED.area_label,
                filters = EXCLUDED.filters,
                access_token_hash = EXCLUDED.access_token_hash,
                trial_started_at = COALESCE(subscribers.trial_started_at, EXCLUDED.trial_started_at),
                trial_ends_at = COALESCE(subscribers.trial_ends_at, EXCLUDED.trial_ends_at),
                plan_code = COALESCE(NULLIF(BTRIM(subscribers.plan_code), ''), 'trial'),
                promo_used = COALESCE(subscribers.promo_used, FALSE),
                updated_at = NOW()
            RETURNING
                {_SUBSCRIBER_COLUMNS}
            """,
            {
                "email": email,
                "threshold": threshold_pct,
                "area": area_label,
                "filters": None if filters is None else Json(filters),
                "trial_started": trial_started_at,
                "trial_ends": trial_ends_at,
                "token_hash": access_token_hash,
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
) -> dict:
    """Ustawia płatny etap w trybie testowym. Nie rusza trialu ani Telegrama."""
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            UPDATE subscribers
            SET plan_code = %s,
                paid_started_at = %s,
                paid_ends_at = %s,
                promo_used = %s,
                updated_at = NOW()
            WHERE id = %s
            RETURNING
                {_SUBSCRIBER_COLUMNS}
            """,
            (plan_code, paid_started_at, paid_ends_at, promo_used, subscriber_id),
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


def consume_link_code(code_hash: str, chat_id: int, now) -> dict:
    ensure_db()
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
            SET telegram_chat_id = NULL, telegram_linked_at = NULL
            WHERE telegram_chat_id = %s AND id <> %s
            """,
            (chat_id, row["subscriber_id"]),
        )
        conn.execute(
            """
            UPDATE subscribers
            SET telegram_chat_id = %s, telegram_linked_at = %s, updated_at = NOW()
            WHERE id = %s
            """,
            (chat_id, now, row["subscriber_id"]),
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


def list_notification_candidates() -> list[dict]:
    """Abonenci z Telegramem i aktywnym trialem, miesiącem 199 zł albo planem 299 zł."""
    ensure_db()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, discount_threshold_pct, telegram_chat_id, area_label
            FROM subscribers
            WHERE telegram_chat_id IS NOT NULL
              AND (
                (
                  COALESCE(NULLIF(BTRIM(plan_code), ''), 'trial') = 'trial'
                  AND trial_ends_at IS NOT NULL
                  AND trial_ends_at > NOW()
                )
                OR (
                  plan_code IN ('promo', 'regular')
                  AND paid_ends_at IS NOT NULL
                  AND paid_ends_at > NOW()
                )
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
                discount_pct, is_opportunity, raw_excerpt, subscriber_id
            )
            VALUES (
                %(source_url)s, %(title)s, %(location_text)s, %(teryt)s, %(price_pln)s, %(area_m2)s,
                %(price_per_m2)s, %(seller_type)s, %(seller_signals)s, %(rcn_median_per_m2)s,
                %(discount_pct)s, %(is_opportunity)s, %(raw_excerpt)s, %(subscriber_id)s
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
) -> list[dict]:
    ensure_db()
    clauses = ["TRUE"]
    params: dict[str, Any] = {}
    if only_private:
        clauses.append("seller_type = 'prywatne'")
    if only_opportunities:
        clauses.append("is_opportunity = TRUE")
    if subscriber_id is not None:
        clauses.append("(subscriber_id = %(subscriber_id)s OR subscriber_id IS NULL)")
        params["subscriber_id"] = subscriber_id
    query = f"""
        SELECT
            id, source_url, title, location_text, teryt, price_pln, area_m2,
            price_per_m2, seller_type, seller_signals, rcn_median_per_m2,
            discount_pct, is_opportunity, raw_excerpt, created_at, subscriber_id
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
            discount_pct, is_opportunity, raw_excerpt, created_at, subscriber_id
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
            SELECT teryt, commune, county, rcn_median_per_m2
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
        if hit:
            matched.append(
                {
                    "teryt": row["teryt"],
                    "commune": row["commune"],
                    "county": row["county"],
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
        "plan_code": plan_code or "trial",
        "paid_started_at": row.get("paid_started_at"),
        "paid_ends_at": row.get("paid_ends_at"),
        "promo_used": bool(row.get("promo_used")),
        "user_id": None if row.get("user_id") is None else int(row["user_id"]),
        "email": row.get("email"),
        "inserted": inserted,
    }


def create_user(email: str, password_hash: str, accepted_terms_at) -> dict:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO users (
                email, password_hash, accepted_terms_at, is_active,
                billing_status, billing_mode, has_used_first_month_promo
            )
            VALUES (%s, %s, %s, TRUE, 'trial', 'trial', FALSE)
            RETURNING
                id, email, created_at, accepted_terms_at, is_active,
                stripe_customer_id, stripe_subscription_id, billing_status,
                billing_mode, paid_until, has_used_first_month_promo
            """,
            (email, password_hash, accepted_terms_at),
        ).fetchone()
        conn.commit()
    return _user_dict(row)


def get_user_by_email(email: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
                id, email, password_hash, created_at, accepted_terms_at, is_active,
                stripe_customer_id, stripe_subscription_id, billing_status,
                billing_mode, paid_until, has_used_first_month_promo
            FROM users
            WHERE LOWER(email) = LOWER(%s)
            """,
            (email,),
        ).fetchone()
    if not row:
        return None
    return _user_dict(row, include_hash=True)


def get_user_by_id(user_id: int) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
                id, email, password_hash, created_at, accepted_terms_at, is_active,
                stripe_customer_id, stripe_subscription_id, billing_status,
                billing_mode, paid_until, has_used_first_month_promo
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
                u.id, u.email, u.created_at, u.accepted_terms_at, u.is_active, s.expires_at,
                u.stripe_customer_id, u.stripe_subscription_id, u.billing_status,
                u.billing_mode, u.paid_until, u.has_used_first_month_promo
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


def get_user_by_stripe_customer_id(customer_id: str) -> dict | None:
    if not customer_id:
        return None
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
                id, email, password_hash, created_at, accepted_terms_at, is_active,
                stripe_customer_id, stripe_subscription_id, billing_status,
                billing_mode, paid_until, has_used_first_month_promo
            FROM users
            WHERE stripe_customer_id = %s
            """,
            (customer_id,),
        ).fetchone()
    if not row:
        return None
    return _user_dict(row, include_hash=True)


def get_user_by_stripe_subscription_id(subscription_id: str) -> dict | None:
    if not subscription_id:
        return None
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
                id, email, password_hash, created_at, accepted_terms_at, is_active,
                stripe_customer_id, stripe_subscription_id, billing_status,
                billing_mode, paid_until, has_used_first_month_promo
            FROM users
            WHERE stripe_subscription_id = %s
            """,
            (subscription_id,),
        ).fetchone()
    if not row:
        return None
    return _user_dict(row, include_hash=True)


def set_user_stripe_customer(user_id: int, customer_id: str) -> dict:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE users
            SET stripe_customer_id = %s
            WHERE id = %s
            RETURNING
                id, email, password_hash, created_at, accepted_terms_at, is_active,
                stripe_customer_id, stripe_subscription_id, billing_status,
                billing_mode, paid_until, has_used_first_month_promo
            """,
            (customer_id, user_id),
        ).fetchone()
        conn.commit()
    if not row:
        raise RuntimeError("Nie znaleziono konta.")
    return _user_dict(row, include_hash=True)


def update_user_billing(
    user_id: int,
    *,
    stripe_customer_id: str | None = None,
    stripe_subscription_id: str | None = None,
    clear_subscription: bool = False,
    billing_status: str | None = None,
    billing_mode: str | None = None,
    paid_until=None,
    has_used_first_month_promo: bool | None = None,
) -> dict:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE users
            SET stripe_customer_id = COALESCE(%s, stripe_customer_id),
                stripe_subscription_id = CASE
                    WHEN %s THEN NULL
                    ELSE COALESCE(%s, stripe_subscription_id)
                END,
                billing_status = COALESCE(%s, billing_status),
                billing_mode = COALESCE(%s, billing_mode),
                paid_until = COALESCE(%s, paid_until),
                has_used_first_month_promo = COALESCE(%s, has_used_first_month_promo)
            WHERE id = %s
            RETURNING
                id, email, password_hash, created_at, accepted_terms_at, is_active,
                stripe_customer_id, stripe_subscription_id, billing_status,
                billing_mode, paid_until, has_used_first_month_promo
            """,
            (
                stripe_customer_id,
                clear_subscription,
                stripe_subscription_id,
                billing_status,
                billing_mode,
                paid_until,
                has_used_first_month_promo,
                user_id,
            ),
        ).fetchone()
        conn.commit()
    if not row:
        raise RuntimeError("Nie znaleziono konta.")
    return _user_dict(row, include_hash=True)


def claim_webhook_event(event_id: str, event_type: str) -> bool:
    """True, gdy zdarzenie jest nowe. False, gdy ten event_id był już zapisany."""
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO stripe_webhook_events (event_id, event_type)
            VALUES (%s, %s)
            ON CONFLICT (event_id) DO NOTHING
            RETURNING event_id
            """,
            (event_id, event_type),
        ).fetchone()
        conn.commit()
    return row is not None


def release_webhook_event(event_id: str) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute("DELETE FROM stripe_webhook_events WHERE event_id = %s", (event_id,))
        conn.commit()


def webhook_event_seen(event_id: str) -> bool:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT event_id FROM stripe_webhook_events WHERE event_id = %s",
            (event_id,),
        ).fetchone()
    return row is not None


def checkout_session_seen(session_id: str) -> bool:
    if not session_id:
        return False
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT session_id FROM stripe_checkout_sessions WHERE session_id = %s",
            (session_id,),
        ).fetchone()
    return row is not None


def apply_paid_access(
    *,
    user_id: int,
    subscriber_id: int | None,
    billing_status: str,
    billing_mode: str,
    paid_until,
    paid_started_at,
    plan_code: str,
    promo_used: bool,
    stripe_customer_id: str | None = None,
    stripe_subscription_id: str | None = None,
    checkout_session_id: str | None = None,
    event_id: str | None = None,
    event_type: str | None = None,
) -> dict:
    """Zapisuje płatny dostęp, synchronizuje abonament i oznacza sesję oraz zdarzenie."""
    ensure_db()
    with connect() as conn:
        if checkout_session_id:
            claimed = conn.execute(
                """
                INSERT INTO stripe_checkout_sessions (session_id, user_id, billing_mode)
                VALUES (%s, %s, %s)
                ON CONFLICT (session_id) DO NOTHING
                RETURNING session_id
                """,
                (checkout_session_id, user_id, billing_mode),
            ).fetchone()
            if claimed is None:
                conn.rollback()
                user = conn.execute(
                    """
                    SELECT
                        id, email, password_hash, created_at, accepted_terms_at, is_active,
                        stripe_customer_id, stripe_subscription_id, billing_status,
                        billing_mode, paid_until, has_used_first_month_promo
                    FROM users
                    WHERE id = %s
                    """,
                    (user_id,),
                ).fetchone()
                return {"applied": False, "user": _user_dict(user, include_hash=True) if user else None}
        user_row = conn.execute(
            """
            UPDATE users
            SET stripe_customer_id = COALESCE(%s, stripe_customer_id),
                stripe_subscription_id = COALESCE(%s, stripe_subscription_id),
                billing_status = %s,
                billing_mode = %s,
                paid_until = %s,
                has_used_first_month_promo = CASE
                    WHEN %s THEN TRUE
                    ELSE has_used_first_month_promo
                END
            WHERE id = %s
            RETURNING
                id, email, password_hash, created_at, accepted_terms_at, is_active,
                stripe_customer_id, stripe_subscription_id, billing_status,
                billing_mode, paid_until, has_used_first_month_promo
            """,
            (
                stripe_customer_id,
                stripe_subscription_id,
                billing_status,
                billing_mode,
                paid_until,
                promo_used,
                user_id,
            ),
        ).fetchone()
        if subscriber_id is not None:
            conn.execute(
                """
                UPDATE subscribers
                SET plan_code = %s,
                    paid_started_at = COALESCE(paid_started_at, %s),
                    paid_ends_at = %s,
                    promo_used = CASE WHEN %s THEN TRUE ELSE promo_used END,
                    user_id = COALESCE(user_id, %s),
                    updated_at = NOW()
                WHERE id = %s
                """,
                (plan_code, paid_started_at, paid_until, promo_used, user_id, subscriber_id),
            )
        if event_id:
            conn.execute(
                """
                INSERT INTO stripe_webhook_events (event_id, event_type)
                VALUES (%s, %s)
                ON CONFLICT (event_id) DO NOTHING
                """,
                (event_id, event_type or ""),
            )
        conn.commit()
    return {"applied": True, "user": _user_dict(user_row, include_hash=True)}


def _user_dict(row: dict, *, include_hash: bool = False) -> dict:
    item = {
        "id": int(row["id"]),
        "email": row["email"],
        "created_at": row["created_at"].isoformat() if row.get("created_at") is not None else None,
        "accepted_terms_at": (
            row["accepted_terms_at"].isoformat() if row.get("accepted_terms_at") is not None else None
        ),
        "is_active": bool(row.get("is_active", True)),
        "stripe_customer_id": row.get("stripe_customer_id"),
        "stripe_subscription_id": row.get("stripe_subscription_id"),
        "billing_status": (row.get("billing_status") or "trial"),
        "billing_mode": (row.get("billing_mode") or "trial"),
        "paid_until": row.get("paid_until"),
        "has_used_first_month_promo": bool(row.get("has_used_first_month_promo")),
    }
    if include_hash:
        item["password_hash"] = row.get("password_hash")
    return item
