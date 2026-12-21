"""Katalog planów, trial, promocja 199 zł i plan regularny 299 zł."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db, upsert_parcel
from app.main import app
from app.plans import (
    PLAN_PROMO,
    PLAN_REGULAR,
    PLAN_TRIAL,
    PlanError,
    assert_can_activate,
    catalog_payload,
    plan_status,
)
from app.telegram import handle_update

WKT = "POLYGON((500000 400000,500010 400000,500010 400010,500000 400010,500000 400000))"


def test_catalog_lists_three_stages_and_pending_payments(monkeypatch):
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    catalog = catalog_payload()
    assert catalog["payments_mode"] == "pending"
    assert "w trakcie aktywacji" in catalog["payments_note"]
    assert catalog["path"] == [PLAN_TRIAL, PLAN_PROMO, PLAN_REGULAR]
    assert catalog["path_label"] == "0 zł → 199 zł → 299 zł/mies."
    codes = [item["code"] for item in catalog["items"]]
    assert codes == [PLAN_TRIAL, PLAN_PROMO, PLAN_REGULAR]
    trial, promo, regular = catalog["items"]
    assert trial["price_pln"] == 0
    assert trial["period_days"] == 7
    assert promo["price_pln"] == 199
    assert promo["compare_at_pln"] == 299
    assert promo["discount_pln"] == 100
    assert regular["price_pln"] == 299
    client = TestClient(app)
    response = client.get("/api/plans")
    assert response.status_code == 200
    body = response.json()
    assert body["items"][1]["price_pln"] == 199
    assert "aktywacji" in body["payments_note"]


def test_plan_status_starts_on_trial_and_points_to_promo_price():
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
    assert status["active"] is True
    assert status["alerts_enabled"] is True
    assert status["days_remaining"] == 7
    assert status["promo_available"] is True
    assert status["next_charge_pln"] == 199
    assert status["can_activate_promo"] is True
    assert status["can_activate_regular"] is False
    ended = plan_status(
        {
            "plan_code": "trial",
            "promo_used": False,
            "trial_started_at": start,
            "trial_ends_at": end,
        },
        now=end,
    )
    assert ended["active"] is False
    assert ended["alerts_enabled"] is False
    assert ended["next_charge_pln"] == 199
    assert "nie są wysyłane" in ended["message"]


def test_promo_is_once_and_regular_follows():
    start = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    subscriber = {
        "plan_code": "trial",
        "promo_used": False,
        "trial_started_at": start,
        "trial_ends_at": start + timedelta(days=7),
        "paid_started_at": None,
        "paid_ends_at": None,
    }
    assert assert_can_activate(subscriber, "promo", now=start) == PLAN_PROMO
    with pytest.raises(PlanError, match="199 zł"):
        assert_can_activate(subscriber, "regular", now=start)

    promo_end = start + timedelta(days=30)
    on_promo = {
        **subscriber,
        "plan_code": "promo",
        "promo_used": True,
        "paid_started_at": start,
        "paid_ends_at": promo_end,
    }
    promo_status = plan_status(on_promo, now=start)
    assert promo_status["active"] is True
    assert promo_status["alerts_enabled"] is True
    assert promo_status["next_charge_pln"] == 299
    assert promo_status["promo_available"] is False
    assert promo_status["can_activate_promo"] is False
    assert promo_status["can_activate_regular"] is True
    with pytest.raises(PlanError, match="wykorzystany"):
        assert_can_activate(on_promo, "promo", now=start)
    assert assert_can_activate(on_promo, "regular", now=start) == PLAN_REGULAR

    expired_promo = plan_status(on_promo, now=promo_end)
    assert expired_promo["active"] is False
    assert expired_promo["alerts_enabled"] is False
    assert expired_promo["next_charge_pln"] == 299

    regular_end = promo_end + timedelta(days=30)
    on_regular = {
        **on_promo,
        "plan_code": "regular",
        "paid_started_at": promo_end,
        "paid_ends_at": regular_end,
    }
    regular_status = plan_status(on_regular, now=promo_end)
    assert regular_status["plan_code"] == PLAN_REGULAR
    assert regular_status["active"] is True
    assert regular_status["next_charge_pln"] == 299
    expired_regular = plan_status(on_regular, now=regular_end)
    assert expired_regular["alerts_enabled"] is False
    assert expired_regular["can_activate_regular"] is True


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
    saved = _signup(client, "test-plan-trial@example.com")
    assert saved["trial"]["active"] is True
    assert saved["trial"]["days_remaining"] == 7
    assert saved["plan"]["plan_code"] == "trial"
    assert saved["plan"]["price_pln"] == 0
    assert saved["plan"]["next_charge_pln"] == 199
    assert saved["plan"]["promo_available"] is True
    assert saved["payments"]["mode"] == "pending"
    assert "199 zł" in saved["message"]

    status = client.get("/api/subscription", headers=_auth(saved["access_token"]))
    assert status.status_code == 200
    body = status.json()
    assert body["trial"]["days_remaining"] == 7
    assert body["plan"]["plan_code"] == "trial"
    assert "email" not in body

    listed = client.get("/api/subscribers")
    assert listed.status_code == 405
    public = client.get("/api/telegram")
    assert public.status_code == 200
    assert public.json()["configured"] is False

    blocked = client.post("/api/subscription/test-plan", json={"plan": "promo"})
    assert blocked.status_code == 401


def test_legacy_trial_row_gets_plan_stage_and_promo_price(client):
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
    assert row["promo_used"] is False
    status = plan_status(
        {
            "plan_code": row["plan_code"],
            "promo_used": row["promo_used"],
            "trial_started_at": datetime.now(timezone.utc),
            "trial_ends_at": row["trial_ends_at"],
        }
    )
    assert status["plan_code"] == "trial"
    assert status["next_charge_pln"] == 199
    assert status["promo_available"] is True


def test_test_plan_switch_promo_once_then_regular(client):
    saved = _signup(client, "test-plan-switch@example.com")
    token = saved["access_token"]
    headers = _auth(token)

    too_soon = client.post("/api/subscription/test-plan", headers=headers, json={"plan": "regular"})
    assert too_soon.status_code == 400
    assert "199 zł" in too_soon.json()["detail"]

    promo = client.post("/api/subscription/test-plan", headers=headers, json={"plan": "promo"})
    assert promo.status_code == 200
    promo_body = promo.json()
    assert promo_body["test_mode"] is True
    assert promo_body["plan"]["plan_code"] == "promo"
    assert promo_body["plan"]["active"] is True
    assert promo_body["plan"]["price_pln"] == 199
    assert promo_body["plan"]["next_charge_pln"] == 299
    assert promo_body["plan"]["promo_available"] is False
    assert promo_body["plan"]["days_remaining"] == 30
    assert "aktywacji" in promo_body["message"]

    again = client.post("/api/subscription/test-plan", headers=headers, json={"plan": "promo"})
    assert again.status_code == 400
    assert "wykorzystany" in again.json()["detail"]

    regular = client.post("/api/subscription/test-plan", headers=headers, json={"plan": "regular"})
    assert regular.status_code == 200
    regular_body = regular.json()
    assert regular_body["plan"]["plan_code"] == "regular"
    assert regular_body["plan"]["price_pln"] == 299
    assert regular_body["plan"]["next_charge_pln"] == 299
    assert regular_body["plan"]["can_activate_regular"] is False

    with connect() as conn:
        row = conn.execute(
            """
            SELECT plan_code, promo_used, paid_ends_at, trial_ends_at
            FROM subscribers
            WHERE email = %s
            """,
            ("test-plan-switch@example.com",),
        ).fetchone()
    assert row["plan_code"] == "regular"
    assert row["promo_used"] is True
    assert row["paid_ends_at"] is not None
    assert row["trial_ends_at"] is not None


def test_alerts_follow_active_trial_promo_and_regular(client, monkeypatch):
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
    assert expired.json()["plan"]["active"] is False
    assert expired.json()["trial"]["active"] is False
    silent = client.post("/api/asking-price", json={"teryt": "TEST_PLAN", "asking_price_pln": 65000})
    assert silent.status_code == 200
    assert sent == [321]

    promo = client.post("/api/subscription/test-plan", headers=_auth(token), json={"plan": "promo"})
    assert promo.status_code == 200
    during_promo = client.post("/api/asking-price", json={"teryt": "TEST_PLAN", "asking_price_pln": 60000})
    assert during_promo.status_code == 200
    assert sent == [321, 321]

    with connect() as conn:
        conn.execute(
            "UPDATE subscribers SET paid_ends_at = NOW() - INTERVAL '1 minute' WHERE email = %s",
            ("test-plan-alerts@example.com",),
        )
        conn.commit()
    after_promo = client.post("/api/asking-price", json={"teryt": "TEST_PLAN", "asking_price_pln": 55000})
    assert after_promo.status_code == 200
    assert sent == [321, 321]

    regular = client.post("/api/subscription/test-plan", headers=_auth(token), json={"plan": "regular"})
    assert regular.status_code == 200
    during_regular = client.post("/api/asking-price", json={"teryt": "TEST_PLAN", "asking_price_pln": 50000})
    assert during_regular.status_code == 200
    assert sent == [321, 321, 321]


def _wipe():
    with connect() as conn:
        conn.execute("DELETE FROM parcels WHERE teryt LIKE 'TEST_%'")
        conn.execute("DELETE FROM users WHERE email LIKE 'test-%@example.com'")
        conn.execute("DELETE FROM subscribers WHERE email LIKE 'test-%@example.com'")
        conn.commit()


def _signup(client, email):
    response = client.post(
        "/api/subscribers",
        json={"email": email, "discount_threshold_pct": 30, "area": "powiat grójecki"},
    )
    assert response.status_code == 200, response.text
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
