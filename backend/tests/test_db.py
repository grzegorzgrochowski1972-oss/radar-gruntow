import pytest

from app.db import connect, init_db, list_parcels, upsert_parcel


def test_startup_schema_adds_asking_prices_and_subscribers():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public'
              AND table_name IN (
                'asking_prices', 'subscribers', 'parcels',
                'telegram_link_codes', 'opportunity_notifications',
                'private_listings', 'users', 'user_sessions',
                'password_reset_tokens', 'paynow_payments',
                'market_listings', 'market_watch', 'market_listing_alerts',
                'market_fetch_cache',
                'plan_watches', 'plan_source_snapshots', 'plan_events',
                'plan_parcel_impacts', 'plan_alert_deliveries',
                'inbound_mailboxes', 'inbound_confirmations', 'inbound_receipts',
                'inbound_listing_alerts', 'parcel_analysis_usage', 'parcel_reports',
                'tender_alert_deliveries', 'invoices',
                'newsletter_issues', 'newsletter_items',
                'newsletter_deliveries', 'newsletter_events'
              )
            """
        ).fetchall()
        columns = conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = 'subscribers'
              AND column_name IN (
                'trial_started_at', 'trial_ends_at', 'telegram_chat_id', 'access_token_hash',
                'plan_code', 'paid_started_at', 'paid_ends_at', 'promo_used',
                'billing_period', 'inwestor_promo_used',
                'telegram_username', 'telegram_display_name',
                'telegram_profile_fetched_at', 'telegram_test_sent_at'
              )
            """
        ).fetchall()
        user_columns = conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = 'users'
              AND column_name IN ('billing_status', 'paid_until', 'has_used_first_month_promo')
            """
        ).fetchall()
    names = {row["table_name"] for row in rows}
    assert names == {
        "asking_prices",
        "subscribers",
        "parcels",
        "telegram_link_codes",
        "opportunity_notifications",
        "private_listings",
        "users",
        "user_sessions",
        "password_reset_tokens",
        "paynow_payments",
        "market_listings",
        "market_watch",
        "market_listing_alerts",
        "market_fetch_cache",
        "plan_watches",
        "plan_source_snapshots",
        "plan_events",
        "plan_parcel_impacts",
        "plan_alert_deliveries",
        "inbound_mailboxes",
        "inbound_confirmations",
        "inbound_receipts",
        "inbound_listing_alerts",
        "parcel_analysis_usage",
        "parcel_reports",
        "tender_alert_deliveries",
        "invoices",
        "newsletter_issues",
        "newsletter_items",
        "newsletter_deliveries",
        "newsletter_events",
    }
    assert {row["column_name"] for row in user_columns} == {
        "billing_status",
        "paid_until",
        "has_used_first_month_promo",
    }
    assert {row["column_name"] for row in columns} == {
        "trial_started_at",
        "trial_ends_at",
        "telegram_chat_id",
        "access_token_hash",
        "plan_code",
        "paid_started_at",
        "paid_ends_at",
        "promo_used",
        "billing_period",
        "inwestor_promo_used",
        "telegram_username",
        "telegram_display_name",
        "telegram_profile_fetched_at",
        "telegram_test_sent_at",
    }


def test_filters_keep_unknown_soil_and_drop_protected():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")

    base = {
        "voivodeship": "mazowieckie",
        "county": "testowy",
        "commune": "Test",
        "precinct": "Test",
        "parcel_number": "1",
        "direct_public_road_access": True,
        "neighbors_100m": 3,
        "rcn_median_per_m2": 20,
        "has_mpzp": False,
    }
    wkt = "POLYGON((500000 400000,500010 400000,500010 400010,500000 400010,500000 400000))"
    upsert_parcel({**base, "teryt": "TEST_KEEP", "area_m2": 5000, "has_protected_soil": False}, {"ok": True}, wkt)
    upsert_parcel(
        {**base, "teryt": "TEST_SOIL", "area_m2": 5000, "has_protected_soil": True, "parcel_number": "2"},
        {"ok": True},
        wkt,
    )
    upsert_parcel(
        {
            **base,
            "teryt": "TEST_PRICE",
            "area_m2": 90000,
            "has_protected_soil": False,
            "rcn_median_per_m2": 80,
            "direct_public_road_access": False,
            "parcel_number": "3",
        },
        {"ok": True},
        wkt,
    )
    try:
        kept = list_parcels(
            {
                "min_area": 1000,
                "max_area": 20000,
                "max_price_m2": 30,
                "only_no_mpzp": True,
                "exclude_soil_1_3": True,
                "require_road": True,
                "min_neighbors": 2,
            }
        )
        ids = {item["teryt"] for item in kept}
        assert "TEST_KEEP" in ids
        assert "TEST_SOIL" not in ids
        assert "TEST_PRICE" not in ids
    finally:
        with connect() as conn:
            conn.execute("DELETE FROM parcels WHERE teryt LIKE 'TEST_%'")
            conn.commit()
