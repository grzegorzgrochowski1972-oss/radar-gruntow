"""Paynow v3: podpis, checkout, webhook i idempotentne księgowanie."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app.paynow_service import calculate_v3_signature, verify_webhook_signature

PASSWORD = "tajnehaslo"
API_KEY = "97a55694-5478-43b5-b406-fb49ebfdd2b5"
SIGNATURE_KEY = "b305b996-bca5-4404-a0b7-2ccea3d2b64b"


def test_v3_signature_matches_paynow_docs_example():
    signature = calculate_v3_signature(
        API_KEY,
        SIGNATURE_KEY,
        "d243fdb3-c287-484a-bb9c-58536f2794c1",
        "",
    )
    assert signature == "fXwLZRwo0WiGll90PPl5oULX9VKA0gpFA/3+E+NRp5E="


def test_webhook_signature_accepts_valid_and_rejects_tampered_or_missing():
    body = b'{"paymentId":"NOLV-8F9-08K-WGD","externalId":"order-1","status":"CONFIRMED"}'
    valid = base64.b64encode(hmac.new(SIGNATURE_KEY.encode("utf-8"), body, hashlib.sha256).digest()).decode("ascii")
    assert verify_webhook_signature(body, valid, SIGNATURE_KEY) is True
    assert verify_webhook_signature(body + b" ", valid, SIGNATURE_KEY) is False
    assert verify_webhook_signature(body, None, SIGNATURE_KEY) is False
    assert verify_webhook_signature(body, "ZmFrZQ==", SIGNATURE_KEY) is False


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


def test_billing_config_unconfigured_and_configured(client, monkeypatch):
    monkeypatch.delenv("PAYNOW_API_KEY", raising=False)
    monkeypatch.delenv("PAYNOW_SIGNATURE_KEY", raising=False)
    guest = client.get("/api/billing/config")
    assert guest.status_code == 200
    body = guest.json()
    assert body["paynow_enabled"] is False
    assert body["currency"] == "PLN"
    assert body["first_month_price_pln"] == 49
    assert body["regular_price_pln"] == 99
    assert body["inwestor_promo_price_pln"] == 49
    assert body["report_pdf_price_pln"] == 39
    assert body["period_days"] == 30
    assert "billing_status" not in body

    monkeypatch.setenv("PAYNOW_API_KEY", API_KEY)
    monkeypatch.setenv("PAYNOW_SIGNATURE_KEY", SIGNATURE_KEY)
    monkeypatch.setenv("PAYNOW_ENV", "sandbox")
    configured = client.get("/api/billing/config")
    assert configured.json()["paynow_enabled"] is True
    assert configured.json()["paynow_env"] == "sandbox"

    _register(client, "test-bill-config@example.com")
    mine = client.get("/api/billing/config")
    payload = mine.json()
    assert payload["billing_status"] == "expired"
    assert payload["plan"]["effective_plan"] == "free"
    assert payload["eligible_for_first_month_promo"] is True
    assert payload["eligible_for_inwestor_promo"] is True
    assert payload["payments"] == []


def test_checkout_requires_login_and_creates_promo_then_regular_payment(client, monkeypatch):
    blocked = client.post("/api/billing/checkout")
    assert blocked.status_code == 401

    monkeypatch.setenv("PAYNOW_API_KEY", API_KEY)
    monkeypatch.setenv("PAYNOW_SIGNATURE_KEY", SIGNATURE_KEY)
    monkeypatch.setenv("PAYNOW_ENV", "sandbox")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://radargruntow.pl")
    captured = {}

    payment_ids = iter(["NOLV-8F9-08K-WGD", "NOLV-8F9-08K-REG"])

    def fake_create_payment(**kwargs):
        captured.update(kwargs)
        payment_id = next(payment_ids)
        return {
            "redirect_url": "https://paywall.sandbox.paynow.pl/TEST-PAY",
            "payment_id": payment_id,
            "status": "NEW",
        }

    monkeypatch.setattr("app.billing.create_payment", fake_create_payment)
    _register(client, "test-bill-checkout@example.com")

    promo = client.post("/api/billing/checkout")
    assert promo.status_code == 200, promo.text
    promo_body = promo.json()
    assert promo_body["redirect_url"].startswith("https://paywall.sandbox.paynow.pl/")
    assert promo_body["amount_pln"] == 49
    assert captured["amount_grosze"] == 4900
    assert "Inwestor" in captured["description"]
    with connect() as conn:
        row = conn.execute(
            "SELECT amount_grosze, status, paynow_payment_id, is_first_month_promo, product_code FROM paynow_payments WHERE external_id = %s",
            (promo_body["order_id"],),
        ).fetchone()
    assert row["amount_grosze"] == 4900
    assert row["product_code"] == "inwestor_promo"
    assert row["status"] == "NEW"
    assert row["paynow_payment_id"] == "NOLV-8F9-08K-WGD"
    assert row["is_first_month_promo"] is True

    _confirm(client, promo_body["order_id"], row["paynow_payment_id"])
    captured.clear()
    regular = client.post("/api/billing/checkout")
    assert regular.status_code == 200, regular.text
    assert regular.json()["amount_pln"] == 99
    assert captured["amount_grosze"] == 9900
    assert "Inwestor" in captured["description"]


def test_webhook_confirms_access_is_idempotent_and_guards_status_order(client, monkeypatch):
    monkeypatch.setenv("PAYNOW_API_KEY", API_KEY)
    monkeypatch.setenv("PAYNOW_SIGNATURE_KEY", SIGNATURE_KEY)
    sent = []
    monkeypatch.setattr(
        "app.billing.send_payment_confirmation_email",
        lambda to, amount_pln, paid_until, product_code=None: sent.append((to, amount_pln, paid_until)) or {"ok": True},
    )
    monkeypatch.setattr(
        "app.billing.create_payment",
        lambda **kwargs: {
            "redirect_url": "https://paywall.sandbox.paynow.pl/TEST-PAY",
            "payment_id": "NOLV-8F9-08K-AAA",
            "status": "NEW",
        },
    )
    _register(client, "test-bill-webhook@example.com")
    checkout = client.post("/api/billing/checkout")
    order_id = checkout.json()["order_id"]

    missing = client.post(
        "/api/billing/paynow/webhook",
        content=b'{"externalId":"%s","status":"CONFIRMED"}' % order_id.encode(),
        headers={"Content-Type": "application/json"},
    )
    assert missing.status_code == 400

    bad = _webhook(client, {"paymentId": "NOLV-8F9-08K-AAA", "externalId": order_id, "status": "CONFIRMED"}, signature="ZmFrZQ==")
    assert bad.status_code == 400

    confirmed = _webhook(
        client,
        {"paymentId": "NOLV-8F9-08K-AAA", "externalId": order_id, "status": "CONFIRMED", "modifiedAt": "2026-12-21T12:00:00"},
    )
    assert confirmed.status_code == 200
    assert confirmed.json() == {"ok": True}
    with connect() as conn:
        user = conn.execute(
            "SELECT billing_status, paid_until, has_used_first_month_promo FROM users WHERE email = %s",
            ("test-bill-webhook@example.com",),
        ).fetchone()
        subscriber = conn.execute(
            "SELECT plan_code, promo_used, paid_ends_at FROM subscribers WHERE email = %s",
            ("test-bill-webhook@example.com",),
        ).fetchone()
        payment = conn.execute(
            "SELECT status, credited_at, invoice_hook_at FROM paynow_payments WHERE external_id = %s",
            (order_id,),
        ).fetchone()
    assert user["billing_status"] == "active"
    assert user["has_used_first_month_promo"] is True
    assert user["paid_until"] is not None
    first_until = user["paid_until"]
    assert subscriber["plan_code"] == "inwestor"
    assert subscriber["promo_used"] is True
    assert subscriber["paid_ends_at"] is not None
    assert payment["status"] == "CONFIRMED"
    assert payment["credited_at"] is not None
    assert payment["invoice_hook_at"] is not None
    assert len(sent) == 1
    assert sent[0][0] == "test-bill-webhook@example.com"
    assert sent[0][1] == 49

    duplicate = _webhook(
        client,
        {"paymentId": "NOLV-8F9-08K-AAA", "externalId": order_id, "status": "CONFIRMED"},
    )
    assert duplicate.status_code == 200
    with connect() as conn:
        again = conn.execute(
            "SELECT paid_until FROM users WHERE email = %s",
            ("test-bill-webhook@example.com",),
        ).fetchone()
    assert again["paid_until"] == first_until
    assert len(sent) == 1

    stale = _webhook(
        client,
        {"paymentId": "NOLV-8F9-08K-AAA", "externalId": order_id, "status": "PENDING"},
    )
    assert stale.status_code == 200
    with connect() as conn:
        status = conn.execute(
            "SELECT status FROM paynow_payments WHERE external_id = %s",
            (order_id,),
        ).fetchone()
    assert status["status"] == "CONFIRMED"

    order = client.get(f"/api/billing/orders/{order_id}")
    assert order.status_code == 200
    assert order.json()["status"] == "CONFIRMED"
    assert order.json()["paid_until"]

    config = client.get("/api/billing/config").json()
    assert config["eligible_for_first_month_promo"] is False
    assert config["billing_status"] == "active"
    assert config["payments"][0]["status"] == "CONFIRMED"


def test_rejected_and_expired_do_not_grant_access(client, monkeypatch):
    monkeypatch.setenv("PAYNOW_API_KEY", API_KEY)
    monkeypatch.setenv("PAYNOW_SIGNATURE_KEY", SIGNATURE_KEY)
    monkeypatch.setattr(
        "app.billing.create_payment",
        lambda **kwargs: {
            "redirect_url": "https://paywall.sandbox.paynow.pl/TEST-PAY",
            "payment_id": "NOLV-8F9-08K-BBB",
            "status": "NEW",
        },
    )
    sent = []
    monkeypatch.setattr(
        "app.billing.send_payment_confirmation_email",
        lambda *args, **kwargs: sent.append(args) or {"ok": True},
    )
    _register(client, "test-bill-reject@example.com")
    checkout = client.post("/api/billing/checkout")
    order_id = checkout.json()["order_id"]
    rejected = _webhook(
        client,
        {"paymentId": "NOLV-8F9-08K-BBB", "externalId": order_id, "status": "REJECTED"},
    )
    assert rejected.status_code == 200
    expired = _webhook(
        client,
        {"paymentId": "NOLV-8F9-08K-BBB", "externalId": order_id, "status": "EXPIRED"},
    )
    assert expired.status_code == 200
    with connect() as conn:
        user = conn.execute(
            "SELECT billing_status, paid_until, has_used_first_month_promo FROM users WHERE email = %s",
            ("test-bill-reject@example.com",),
        ).fetchone()
        payment = conn.execute(
            "SELECT status, credited_at FROM paynow_payments WHERE external_id = %s",
            (order_id,),
        ).fetchone()
        subscriber = conn.execute(
            "SELECT plan_code, paid_ends_at FROM subscribers WHERE email = %s",
            ("test-bill-reject@example.com",),
        ).fetchone()
    assert user["paid_until"] is None
    assert user["has_used_first_month_promo"] is False
    assert payment["status"] == "EXPIRED"
    assert payment["credited_at"] is None
    assert subscriber["plan_code"] == "free"
    assert subscriber["paid_ends_at"] is None
    assert sent == []


def test_checkout_disabled_without_keys(client, monkeypatch):
    monkeypatch.delenv("PAYNOW_API_KEY", raising=False)
    monkeypatch.delenv("PAYNOW_SIGNATURE_KEY", raising=False)
    _register(client, "test-bill-off@example.com")
    response = client.post("/api/billing/checkout")
    assert response.status_code == 503
    assert "aktywacji" in response.json()["detail"]


def _register(client, email):
    created = client.post(
        "/api/auth/register",
        json={"email": email, "password": PASSWORD, "accepted_terms": True},
    )
    assert created.status_code == 200, created.text
    return created.json()


def _confirm(client, order_id, payment_id):
    response = _webhook(
        client,
        {"paymentId": payment_id, "externalId": order_id, "status": "CONFIRMED"},
    )
    assert response.status_code == 200, response.text


def _webhook(client, payload, signature=None):
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if signature is None:
        signature = base64.b64encode(
            hmac.new(SIGNATURE_KEY.encode("utf-8"), raw, hashlib.sha256).digest()
        ).decode("ascii")
    return client.post(
        "/api/billing/paynow/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "Signature": signature},
    )


def _wipe():
    with connect() as conn:
        conn.execute("DELETE FROM users WHERE email LIKE 'test-%@example.com'")
        conn.execute("DELETE FROM subscribers WHERE email LIKE 'test-%@example.com'")
        conn.commit()
