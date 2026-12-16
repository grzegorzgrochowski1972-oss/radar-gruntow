import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db, upsert_parcel
from app.main import app

WKT = "POLYGON((500000 400000,500010 400000,500010 400010,500000 400010,500000 400000))"


def test_analyze_requires_a_query_or_a_click():
    client = TestClient(app)
    response = client.post("/api/analyze", json={})
    assert response.status_code == 400


def test_tenders_do_not_invent_listings():
    client = TestClient(app)
    response = client.get("/api/tenders")
    assert response.status_code == 200
    body = response.json()
    assert body["items"] == []
    assert "KOWR" in body["message"] or "przetarg" in body["message"].lower() or "BIP" in body["message"]


def test_subscriber_list_is_not_public_and_bad_email_is_rejected():
    client = TestClient(app)
    missing = client.get("/api/subscribers")
    assert missing.status_code == 405
    assert "items" not in missing.json()
    rejected = client.post("/api/subscribers", json={"email": "nie-adres", "discount_threshold_pct": 30})
    assert rejected.status_code == 400
    assert "e-mail" in rejected.json()["detail"]


@pytest.fixture
def client():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")
    test_client = TestClient(app)
    yield test_client
    with connect() as conn:
        conn.execute("DELETE FROM parcels WHERE teryt LIKE 'TEST_%'")
        conn.execute("DELETE FROM subscribers WHERE email LIKE 'test-offer%@example.com'")
        conn.commit()


def test_asking_price_shows_thirty_percent_discount_and_saves_subscriber(client):
    upsert_parcel(
        _summary("TEST_OFFER", rcn_median_per_m2=100),
        {
            "teryt": "TEST_OFFER",
            "valuation": {
                "ready": True,
                "n": 3,
                "median_per_m2": 100,
                "area_m2_used": 1000,
                "disclaimer": "orientacja, nie operat",
            },
            "area": {"ewid_m2": 5000},
            "filter_area_m2": 5000,
        },
        WKT,
    )
    upsert_parcel(
        _summary("TEST_THIN", rcn_median_per_m2=None, parcel_number="2"),
        {
            "teryt": "TEST_THIN",
            "valuation": {
                "ready": False,
                "n": 2,
                "median_per_m2": 100,
                "area_m2_used": 1000,
                "empty_note": "Za mało porównywalnych transakcji",
            },
            "area": {"ewid_m2": 1000},
        },
        WKT,
    )

    exact = client.post("/api/asking-price", json={"teryt": "TEST_OFFER", "asking_price_pln": 70000})
    assert exact.status_code == 200
    body = exact.json()
    assert body["saved"] is True
    assert body["asking_price_pln"] == 70000
    assert body["asking_per_m2"] == 70
    assert body["rcn_median_per_m2"] == 100
    assert body["discount_pct"] == 30
    assert body["threshold_pct"] == 30
    assert body["meets_threshold"] is True
    assert body["comparable"] is True
    assert "operat" in body["disclaimer"]

    again = client.get("/api/asking-price", params={"teryt": "TEST_OFFER"})
    assert again.status_code == 200
    assert again.json()["item"]["discount_pct"] == 30
    assert again.json()["item"]["meets_threshold"] is True

    missed = client.post("/api/asking-price", json={"teryt": " TEST_OFFER ", "asking_price_pln": 90000})
    assert missed.status_code == 200
    assert missed.json()["asking_per_m2"] == 90
    assert missed.json()["discount_pct"] == 10
    assert missed.json()["meets_threshold"] is False

    blocked = client.post("/api/asking-price", json={"teryt": "TEST_THIN", "asking_price_pln": 1000})
    assert blocked.status_code == 200
    blocked_body = blocked.json()
    assert blocked_body["comparable"] is False
    assert blocked_body["discount_pct"] is None
    assert blocked_body["meets_threshold"] is None
    assert blocked_body["rcn_median_per_m2"] is None

    missing = client.post("/api/asking-price", json={"teryt": "TEST_BRAK", "asking_price_pln": 1000})
    assert missing.status_code == 404

    saved = client.post(
        "/api/subscribers",
        json={
            "email": "Test-Offer@Example.com",
            "discount_threshold_pct": 30,
            "area": "powiat grójecki",
            "filters": {"min_area": 1000, "max_area": 20000, "require_road": True, "secret": "nie zapisuj"},
        },
    )
    assert saved.status_code == 200
    saved_body = saved.json()
    assert saved_body["ok"] is True
    assert saved_body["saved"] is True
    assert saved_body["updated"] is False
    assert saved_body["discount_threshold_pct"] == 30
    assert saved_body["area"] == "powiat grójecki"
    assert "zapisany" in saved_body["message"].lower()
    assert "items" not in saved_body
    assert "email" not in saved_body

    with connect() as conn:
        row = conn.execute(
            "SELECT email, discount_threshold_pct, area_label, filters FROM subscribers WHERE email = %s",
            ("test-offer@example.com",),
        ).fetchone()
    assert row["email"] == "test-offer@example.com"
    assert float(row["discount_threshold_pct"]) == 30
    assert row["area_label"] == "powiat grójecki"
    assert row["filters"]["min_area"] == 1000
    assert row["filters"]["require_road"] is True
    assert "secret" not in row["filters"]

    updated = client.post(
        "/api/subscribers",
        json={"email": "test-offer@example.com", "area": "powiat grójecki"},
    )
    assert updated.status_code == 200
    assert updated.json()["updated"] is True
    assert updated.json()["discount_threshold_pct"] == 30

    with connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM subscribers WHERE email = %s",
            ("test-offer@example.com",),
        ).fetchone()
    assert count["n"] == 1

    listed = client.get("/api/parcels")
    assert listed.status_code == 200
    blob = listed.text.lower()
    assert "test-offer@example.com" not in blob


def _summary(teryt, **overrides):
    base = {
        "teryt": teryt,
        "voivodeship": "mazowieckie",
        "county": "testowy",
        "commune": "Test",
        "precinct": "Test",
        "parcel_number": "26",
        "area_m2": 1000,
        "has_mpzp": False,
        "has_protected_soil": False,
        "direct_public_road_access": True,
        "neighbors_100m": 1,
        "rcn_median_per_m2": 100,
    }
    base.update(overrides)
    return base
