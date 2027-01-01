"""Katalog planów, trial, promocja Inwestor 49 zł i migracja starego cennika."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db, upsert_parcel
from app.main import app
from app.plans import (
    PLAN_COMP,
    PLAN_FREE,
    PLAN_INWESTOR,
    PLAN_PRO,
    PLAN_START,
    PLAN_TRIAL,
    PRODUCT_INWESTOR_MONTH,
    PRODUCT_INWESTOR_PROMO,
    PlanError,
    assert_can_activate,
    catalog_payload,
    entitlements,
    plan_status,
)
from app.telegram import handle_update

WKT = "POLYGON((500000 400000,500010 400000,500010 400010,500000 400010,500000 400000))"


def test_catalog_lists_four_plans_and_gross_prices():
    catalog = catalog_payload()
    assert catalog["payments_mode"] in {"paynow", "pending"}
    assert catalog["prices_are_gross"] is True
    codes = [item["code"] for item in catalog["items"]]
    assert codes == [PLAN_FREE, PLAN_START, PLAN_INWESTOR, PLAN_PRO]
    free, start, inwestor, pro = catalog["items"]
    assert free["price_pln"] == 0
    assert start["price_pln"] == 49
    assert start["price_year_pln"] == 490
    assert inwestor["price_pln"] == 99
    assert inwestor["price_year_pln"] == 990
    assert inwestor["highlight"] is True
    assert inwestor["highlight_label"] == "Najczęściej wybierany"
    assert pro["price_pln"] == 199
    assert pro["price_year_pln"] == 1990
    assert catalog["report_pdf_price_pln"] == 39
    client = TestClient(app)
    response = client.get("/api/plans")
    assert response.status_code == 200
    body = response.json()
    assert body["items"][2]["price_pln"] == 99
    assert "Paynow" in body["payments_note"]


def test_plan_status_starts_on_trial_with_inwestor_features():
    start = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    end = start + timedelta(days=7)
    status = plan_status(
        {
            "plan_code": None,
            "promo_used": None,
            "trial_started_at": start,
            "trial_ends_at": end,
        },
        now=start,
    )
    assert status["plan_code"] == PLAN_TRIAL
    assert status["effective_plan"] == PLAN_TRIAL
    assert status["active"] is True
    assert status["alerts_enabled"] is True
    assert status["entitlements"]["inbound_email"] is True
    assert status["days_remaining"] == 7
    assert status["promo_available"] is True
    assert status["next_charge_pln"] == 49
    ended = plan_status(
        {
            "plan_code": "trial",
            "promo_used": False,
            "trial_started_at": start,
            "trial_ends_at": end,
        },
        now=end,
    )
    assert ended["effective_plan"] == PLAN_FREE
    assert ended["alerts_enabled"] is False
    assert ended["entitlements"]["parcel_analyses_monthly_limit"] == 5
    assert ended["next_charge_pln"] == 49


def test_inwestor_promo_is_once_then_regular_price():
    start = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    subscriber = {
        "plan_code": "trial",
        "promo_used": False,
        "trial_started_at": start,
        "trial_ends_at": start + timedelta(days=7),
        "paid_started_at": None,
        "paid_ends_at": None,
    }
    assert assert_can_activate(subscriber, "inwestor_promo", now=start) == PRODUCT_INWESTOR_PROMO
    assert_can_activate(subscriber, "start", now=start)

    promo_end = start + timedelta(days=30)
    on_promo = {
        **subscriber,
        "plan_code": "inwestor",
        "promo_used": True,
        "inwestor_promo_used": True,
        "paid_started_at": start,
        "paid_ends_at": promo_end,
        "billing_period": "month",
    }
    promo_status = plan_status(on_promo, now=start)
    assert promo_status["active"] is True
    assert promo_status["alerts_enabled"] is True
    assert promo_status["next_charge_pln"] == 99
    assert promo_status["promo_available"] is False
    with pytest.raises(PlanError, match="49 zł"):
        assert_can_activate(on_promo, "inwestor_promo", now=start)
    assert assert_can_activate(on_promo, "inwestor", now=start) == PRODUCT_INWESTOR_MONTH

    expired = plan_status(on_promo, now=promo_end)
    assert expired["effective_plan"] == PLAN_FREE
    assert expired["alerts_enabled"] is False


def test_entitlements_start_inwestor_pro_and_comp():
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    paid = {
        "paid_started_at": now,
        "paid_ends_at": now + timedelta(days=30),
        "trial_started_at": now - timedelta(days=10),
        "trial_ends_at": now - timedelta(days=3),
        "promo_used": True,
    }
    start = entitlements({**paid, "plan_code": "start"}, now=now)
    assert start["alerts"] is True
    assert start["max_gminy"] == 2
    assert start["inbound_email"] is False
    assert start["pdf_reports_unlimited"] is False
    inwestor = entitlements({**paid, "plan_code": "inwestor"}, now=now)
    assert inwestor["inbound_email"] is True
    assert inwestor["max_gminy"] is None
    pro = entitlements({**paid, "plan_code": "pro"}, now=now)
    assert pro["pdf_reports_unlimited"] is True
    assert pro["team"] is True
    assert pro["team_invites_ready"] is False
    comp = entitlements(
        {
            "plan_code": "comp",
            "paid_started_at": now,
            "paid_ends_at": datetime(2027, 12, 31, 23, 59, tzinfo=timezone.utc),
            "trial_started_at": now,
            "trial_ends_at": datetime(2027, 12, 31, 23, 59, tzinfo=timezone.utc),
        },
        now=now,
    )
    assert comp["effective_plan"] == PLAN_COMP
    assert comp["pdf_reports_unlimited"] is True
    assert comp["inbound_email"] is True


@pytest.fixture
def client():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")
    _wipe()
    test_client = TestClient(app)
    yield test_client
    _wipe()


def test_signup_starts_trial_and_existing_endpoints_stay_compatible(client):
    created = client.post(
        "/api/subscribers",
        json={"email": "test-plan-trial@example.com", "discount_threshold_pct": 30, "area": "powiat grójecki"},
    )
    assert created.status_code == 200, created.text
    saved = created.json()
    assert saved["trial"]["active"] is False
    assert saved["plan"]["plan_code"] == "free"
    assert saved["plan"]["price_pln"] == 0
    assert saved["entitlements"]["inbound_email"] is False
    assert saved["payments"]["mode"] in {"paynow", "pending"}
    assert "Darmowy" in saved["message"]

    status = client.get("/api/subscription", headers=_auth(saved["access_token"]))
    assert status.status_code == 200
    body = status.json()
    assert body["trial"]["active"] is False
    assert body["plan"]["plan_code"] == "free"
    assert "email" not in body

    listed = client.get("/api/subscribers")
    assert listed.status_code == 405
    public = client.get("/api/telegram")
    assert public.status_code == 200
    assert public.json()["configured"] is False

    blocked = client.post("/api/subscription/test-plan", json={"plan": "inwestor_promo"})
    assert blocked.status_code == 401


def test_legacy_trial_row_gets_plan_stage(client):
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO subscribers (
                email, discount_threshold_pct, trial_started_at, trial_ends_at,
                access_token_hash, plan_code, promo_used
            )
            VALUES (
                'test-legacy@example.com', 30, NOW(), NOW() + INTERVAL '7 days',
                'legacy-hash', NULL, NULL
            )
            """
        )
        conn.commit()
    init_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT plan_code, promo_used, trial_ends_at
            FROM subscribers
            WHERE email = %s
            """,
            ("test-legacy@example.com",),
        ).fetchone()
    assert row["plan_code"] == "trial"
    status = plan_status(
        {
            "plan_code": row["plan_code"],
            "promo_used": row["promo_used"],
            "trial_started_at": datetime.now(timezone.utc),
            "trial_ends_at": row["trial_ends_at"],
        }
    )
    assert status["plan_code"] == "trial"
    assert status["next_charge_pln"] == 49
    assert status["promo_available"] is True


def test_migration_maps_paid_plans_and_long_trials(client):
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO subscribers (
                email, discount_threshold_pct, trial_started_at, trial_ends_at,
                plan_code, promo_used, paid_started_at, paid_ends_at
            )
            VALUES
                ('test-mig-promo@example.com', 30, NOW() - INTERVAL '40 days', NOW() - INTERVAL '33 days',
                 'promo', TRUE, NOW() - INTERVAL '5 days', NOW() + INTERVAL '25 days'),
                ('test-mig-regular@example.com', 30, NOW() - INTERVAL '80 days', NOW() - INTERVAL '73 days',
                 'regular', TRUE, NOW() - INTERVAL '10 days', NOW() + INTERVAL '20 days'),
                ('test-mig-long@example.com', 30, NOW(), NOW() + INTERVAL '400 days',
                 'trial', FALSE, NULL, NULL)
            """
        )
        conn.commit()
    init_db()
    with connect() as conn:
        promo = conn.execute(
            "SELECT plan_code, paid_ends_at FROM subscribers WHERE email = %s",
            ("test-mig-promo@example.com",),
        ).fetchone()
        regular = conn.execute(
            "SELECT plan_code FROM subscribers WHERE email = %s",
            ("test-mig-regular@example.com",),
        ).fetchone()
        long_trial = conn.execute(
            "SELECT plan_code, paid_ends_at FROM subscribers WHERE email = %s",
            ("test-mig-long@example.com",),
        ).fetchone()
    assert promo["plan_code"] == "inwestor"
    assert promo["paid_ends_at"] is not None
    assert regular["plan_code"] == "inwestor"
    assert long_trial["plan_code"] == "comp"
    assert long_trial["paid_ends_at"] is not None


def test_comp_subscriber_id_4_migration(client):
    with connect() as conn:
        conn.execute("DELETE FROM subscribers WHERE id = 4")
        conn.execute(
            """
            INSERT INTO subscribers (
                id, email, discount_threshold_pct, trial_started_at, trial_ends_at, plan_code, promo_used
            )
            VALUES (
                4, 'test-comp4@example.com', 30, NOW(), TIMESTAMPTZ '2027-12-31 23:59:59+00',
                'trial', FALSE
            )
            """
        )
        conn.execute("SELECT setval(pg_get_serial_sequence('subscribers', 'id'), GREATEST((SELECT MAX(id) FROM subscribers), 4))")
        conn.commit()
    init_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT plan_code, paid_ends_at FROM subscribers WHERE id = 4"
        ).fetchone()
    assert row["plan_code"] == "comp"
    assert row["paid_ends_at"] is not None
    status = plan_status(
        {
            "plan_code": "comp",
            "paid_started_at": datetime.now(timezone.utc),
            "paid_ends_at": row["paid_ends_at"],
            "trial_started_at": datetime.now(timezone.utc),
            "trial_ends_at": row["paid_ends_at"],
        }
    )
    assert status["effective_plan"] == PLAN_COMP
    assert status["entitlements"]["pdf_reports_unlimited"] is True


def test_test_plan_switch_inwestor_promo_once(client):
    saved = _signup(client, "test-plan-switch@example.com")
    token = saved["access_token"]
    headers = _auth(token)

    promo = client.post("/api/subscription/test-plan", headers=headers, json={"plan": "inwestor_promo"})
    assert promo.status_code == 200, promo.text
    promo_body = promo.json()
    assert promo_body["test_mode"] is True
    assert promo_body["plan"]["plan_code"] == "inwestor"
    assert promo_body["plan"]["active"] is True
    assert promo_body["plan"]["price_pln"] == 99
    assert promo_body["plan"]["promo_available"] is False
    assert promo_body["plan"]["days_remaining"] == 30

    again = client.post("/api/subscription/test-plan", headers=headers, json={"plan": "inwestor_promo"})
    assert again.status_code == 400
    assert "49 zł" in again.json()["detail"]

    regular = client.post("/api/subscription/test-plan", headers=headers, json={"plan": "inwestor"})
    assert regular.status_code == 200
    assert regular.json()["plan"]["plan_code"] == "inwestor"

    with connect() as conn:
        row = conn.execute(
            """
            SELECT plan_code, promo_used, paid_ends_at, trial_ends_at
            FROM subscribers
            WHERE email = %s
            """,
            ("test-plan-switch@example.com",),
        ).fetchone()
    assert row["plan_code"] == "inwestor"
    assert row["promo_used"] is True
    assert row["paid_ends_at"] is not None


def test_alerts_follow_active_trial_and_paid_plan(client, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:test-token")
    monkeypatch.setattr("app.main.bot_username", lambda: None)
    sent = []
    monkeypatch.setattr("app.notify.deliver", lambda chat_id, text: sent.append(chat_id) or 11)
    _ready_parcel("TEST_PLAN")

    saved = _signup(client, "test-plan-alerts@example.com")
    token = saved["access_token"]
    link = client.post("/api/telegram/link", headers=_auth(token))
    handle_update(
        {"update_id": 21, "message": {"text": f"/start {link.json()['code']}", "chat": {"id": 321}}},
        _Bot(),
    )

    first = client.post("/api/asking-price", json={"teryt": "TEST_PLAN", "asking_price_pln": 70000})
    assert first.status_code == 200
    assert sent == [321]

    with connect() as conn:
        conn.execute(
            "UPDATE subscribers SET trial_ends_at = NOW() - INTERVAL '1 minute' WHERE email = %s",
            ("test-plan-alerts@example.com",),
        )
        conn.commit()
    expired = client.get("/api/subscription", headers=_auth(token))
    assert expired.json()["plan"]["effective_plan"] == "free"
    silent = client.post("/api/asking-price", json={"teryt": "TEST_PLAN", "asking_price_pln": 65000})
    assert silent.status_code == 200
    assert sent == [321]

    promo = client.post("/api/subscription/test-plan", headers=_auth(token), json={"plan": "inwestor_promo"})
    assert promo.status_code == 200
    during_promo = client.post("/api/asking-price", json={"teryt": "TEST_PLAN", "asking_price_pln": 60000})
    assert during_promo.status_code == 200
    assert sent == [321, 321]


def _wipe():
    with connect() as conn:
        conn.execute("DELETE FROM parcels WHERE teryt LIKE 'TEST_%'")
        conn.execute("DELETE FROM users WHERE email LIKE 'test-%@example.com'")
        conn.execute("DELETE FROM subscribers WHERE email LIKE 'test-%@example.com' OR email = 'test-comp4@example.com'")
        conn.commit()


def _signup(client, email):
    response = client.post(
        "/api/subscribers",
        json={"email": email, "discount_threshold_pct": 30, "area": "powiat grójecki"},
    )
    assert response.status_code == 200, response.text
    with connect() as conn:
        conn.execute(
            """
            UPDATE subscribers
            SET trial_started_at = NOW(),
                trial_ends_at = NOW() + INTERVAL '7 days',
                plan_code = 'trial'
            WHERE LOWER(email) = LOWER(%s)
            """,
            (email,),
        )
        conn.commit()
    return response.json()


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _ready_parcel(teryt):
    upsert_parcel(
        {
            "teryt": teryt,
            "voivodeship": "mazowieckie",
            "county": "powiat grójecki",
            "commune": "Grójec",
            "precinct": "Zakrzewska Wola",
            "parcel_number": "26",
            "area_m2": 1000,
            "has_mpzp": False,
            "has_protected_soil": False,
            "direct_public_road_access": True,
            "neighbors_100m": 1,
            "rcn_median_per_m2": 100,
        },
        {
            "teryt": teryt,
            "voivodeship": "mazowieckie",
            "county": "powiat grójecki",
            "commune": "Grójec",
            "precinct": "Zakrzewska Wola",
            "valuation": {
                "ready": True,
                "n": 3,
                "median_per_m2": 100,
                "area_m2_used": 1000,
                "disclaimer": "orientacja, nie operat",
            },
            "area": {"ewid_m2": 1000},
            "road": {"direct_public_road_access": True},
            "soil": {"has_protected_soil_1_3": False},
            "flood": {"value": False},
            "natura": {"value": False},
        },
        WKT,
    )


class _Bot:
    def __init__(self):
        self.replies = []

    def send_message(self, chat_id, text):
        self.replies.append((chat_id, text))
        return {"message_id": len(self.replies)}
