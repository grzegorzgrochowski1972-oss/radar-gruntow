"""Limity planu Darmowy, okazje w przetargach, raport PDF i hak faktury."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db, record_parcel_analysis, upsert_parcel
from app.invoicing import on_payment_completed
from app.main import app
from app.parcel_pdf import build_parcel_pdf
from app.plans import entitlements

WKT = "POLYGON((500000 400000,500010 400000,500010 400010,500000 400010,500000 400000))"
PASSWORD = "tajnehaslo"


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


def test_pdf_builder_returns_pdf_bytes():
    payload = build_parcel_pdf(
        {
            "teryt": "140605_5.0041.26",
            "commune": "Grójec",
            "county": "grójecki",
            "voivodeship": "mazowieckie",
            "precinct": "Zakrzewska Wola",
            "parcel_number": "26",
            "area": {"ewid_m2": 1000, "geom_m2": 990},
            "valuation": {"ready": True, "median_per_m2": 100, "n": 3, "value_low": 80000, "value_high": 120000},
            "verdict": {"label": "wymaga sprawdzenia"},
        }
    )
    assert payload.startswith(b"%PDF")
    assert len(payload) > 200


def test_invoice_hook_skips_incomplete_payload():
    assert on_payment_completed({"external_id": "x", "product_code": "inwestor_month", "amount_brutto_pln": 99}) is None


def test_free_plan_limits_analyses_and_hides_tender_okazje(client, monkeypatch):
    _register(client, "test-free-limit@example.com")
    with connect() as conn:
        conn.execute(
            "UPDATE subscribers SET trial_ends_at = NOW() - INTERVAL '1 minute', plan_code = 'trial' WHERE email = %s",
            ("test-free-limit@example.com",),
        )
        conn.commit()
        subscriber = conn.execute(
            "SELECT id FROM subscribers WHERE email = %s",
            ("test-free-limit@example.com",),
        ).fetchone()
    for index in range(5):
        record_parcel_analysis(subscriber["id"], f"TEST_FREE_{index}")

    monkeypatch.setattr(
        "app.main.lookup",
        lambda query=None, lon=None, lat=None: {
            "teryt": "TEST_FREE_NEW",
            "wkt": WKT,
            "voivodeship": "mazowieckie",
            "county": "powiat grójecki",
            "commune": "Grójec",
            "precinct": "Zakrzewska Wola",
            "parcel_number": "99",
            "area": {"ewid_m2": 1000},
            "valuation": {"ready": False},
            "filter_area_m2": 1000,
        },
    )
    blocked = client.post("/api/analyze", json={"query": "TEST_FREE_NEW"})
    assert blocked.status_code == 403
    assert "5 analiz" in blocked.json()["detail"]

    tenders = client.get("/api/tenders")
    assert tenders.status_code == 200
    body = tenders.json()
    assert body.get("okazje_locked") is True
    locked_filter = client.get("/api/tenders?only_opportunities=1")
    assert locked_filter.status_code == 403

    inbound = client.get("/api/inbound/mailbox")
    assert inbound.status_code == 403
    market = client.get("/api/market/listings")
    assert market.status_code == 403
    evaluate = client.post("/api/listings/evaluate", json={"text": "Działka 1000 m2, 80000 zł, Grójec"})
    assert evaluate.status_code == 403


def test_start_plan_blocks_third_gmina_and_inbound(client):
    _register(client, "test-start-limit@example.com")
    switched = client.post("/api/subscription/test-plan", json={"plan": "start"})
    assert switched.status_code == 200, switched.text
    first = client.post("/api/plan-watches", json={"kind": "gmina", "gmina_teryt": "140605", "commune": "Grójec"})
    assert first.status_code == 200, first.text
    second = client.post("/api/plan-watches", json={"kind": "gmina", "gmina_teryt": "141804", "commune": "Piaseczno"})
    assert second.status_code == 200, second.text
    third = client.post("/api/plan-watches", json={"kind": "gmina", "gmina_teryt": "142102", "commune": "Pruszków"})
    assert third.status_code == 403
    inbound = client.get("/api/inbound/mailbox")
    assert inbound.status_code == 403
    ents = entitlements(
        {
            "plan_code": "start",
            "paid_started_at": datetime.now(timezone.utc),
            "paid_ends_at": datetime.now(timezone.utc) + timedelta(days=30),
            "trial_ends_at": datetime.now(timezone.utc) - timedelta(days=1),
            "trial_started_at": datetime.now(timezone.utc) - timedelta(days=8),
        }
    )
    assert ents["max_gminy"] == 2


def test_report_purchase_flow_and_invoice_fields(client, monkeypatch):
    monkeypatch.setenv("PAYNOW_API_KEY", "97a55694-5478-43b5-b406-fb49ebfdd2b5")
    monkeypatch.setenv("PAYNOW_SIGNATURE_KEY", "b305b996-bca5-4404-a0b7-2ccea3d2b64b")
    monkeypatch.setenv("PAYNOW_ENV", "sandbox")
    monkeypatch.setattr(
        "app.billing.create_payment",
        lambda **kwargs: {
            "redirect_url": "https://paywall.sandbox.paynow.pl/TEST-PAY",
            "payment_id": "NOLV-8F9-08K-PDF",
            "status": "NEW",
        },
    )
    monkeypatch.setattr(
        "app.billing.send_payment_confirmation_email",
        lambda *args, **kwargs: {"ok": True},
    )
    hooks = []
    monkeypatch.setattr("app.billing.on_payment_completed", lambda payment: hooks.append(payment))
    _register(client, "test-report@example.com")
    _ready_parcel("TEST_REPORT")
    missing = client.post("/api/billing/checkout", json={"product_code": "report_pdf"})
    assert missing.status_code == 400
    checkout = client.post(
        "/api/billing/checkout",
        json={
            "product_code": "report_pdf",
            "teryt": "TEST_REPORT",
            "invoice": {
                "company": True,
                "nip": "1234567890",
                "company_name": "Testowa Firma",
                "address": "ul. Testowa 1, Warszawa",
            },
        },
    )
    assert checkout.status_code == 200, checkout.text
    assert checkout.json()["amount_pln"] == 39
    order_id = checkout.json()["order_id"]
    with connect() as conn:
        row = conn.execute(
            """
            SELECT invoice_company, invoice_nip, invoice_company_name, invoice_address, product_code, teryt
            FROM paynow_payments WHERE external_id = %s
            """,
            (order_id,),
        ).fetchone()
    assert row["invoice_company"] is True
    assert row["invoice_nip"] == "1234567890"
    assert row["product_code"] == "report_pdf"
    _confirm(client, order_id, "NOLV-8F9-08K-PDF")
    reports = client.get("/api/reports")
    assert reports.status_code == 200
    items = reports.json()["items"]
    assert len(items) == 1
    assert items[0]["teryt"] == "TEST_REPORT"
    pdf = client.get(f"/api/reports/{items[0]['id']}")
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")
    assert len(hooks) == 1
    assert hooks[0]["product_code"] == "report_pdf"
    assert hooks[0]["buyer"]["nip"] == "1234567890"
    duplicate = _confirm_raw(client, order_id, "NOLV-8F9-08K-PDF")
    assert duplicate.status_code == 200
    assert len(hooks) == 1
    again = client.get("/api/reports").json()["items"]
    assert len(again) == 1


def test_pro_includes_pdf_without_payment(client):
    _register(client, "test-pro-pdf@example.com")
    switched = client.post("/api/subscription/test-plan", json={"plan": "pro"})
    assert switched.status_code == 200, switched.text
    _ready_parcel("TEST_PROPDF")
    created = client.post("/api/reports/pdf", json={"teryt": "TEST_PROPDF"})
    assert created.status_code == 200, created.text
    report_id = created.json()["report"]["id"]
    pdf = client.get(f"/api/reports/{report_id}")
    assert pdf.status_code == 200
    assert pdf.headers["content-type"].startswith("application/pdf")


def _register(client, email):
    created = client.post(
        "/api/auth/register",
        json={"email": email, "password": PASSWORD, "accepted_terms": True},
    )
    assert created.status_code == 200, created.text
    return created.json()


def _confirm(client, order_id, payment_id):
    response = _confirm_raw(client, order_id, payment_id)
    assert response.status_code == 200, response.text


def _confirm_raw(client, order_id, payment_id):
    import base64
    import hashlib
    import hmac
    import json

    payload = {"paymentId": payment_id, "externalId": order_id, "status": "CONFIRMED"}
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    signature = base64.b64encode(
        hmac.new(b"b305b996-bca5-4404-a0b7-2ccea3d2b64b", raw, hashlib.sha256).digest()
    ).decode("ascii")
    return client.post(
        "/api/billing/paynow/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "Signature": signature},
    )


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
            "commune": "Grójec",
            "county": "grójecki",
            "voivodeship": "mazowieckie",
            "precinct": "Zakrzewska Wola",
            "parcel_number": "26",
            "area": {"ewid_m2": 1000, "geom_m2": 990},
            "valuation": {"ready": True, "median_per_m2": 100, "n": 3},
            "verdict": {"label": "wymaga sprawdzenia"},
        },
        WKT,
    )


def _wipe():
    with connect() as conn:
        conn.execute("DELETE FROM parcels WHERE teryt LIKE 'TEST_%'")
        conn.execute("DELETE FROM users WHERE email LIKE 'test-%@example.com'")
        conn.execute("DELETE FROM subscribers WHERE email LIKE 'test-%@example.com'")
        conn.commit()
