"""Konfiguracja płatności, Checkout, portal i webhook Stripe."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app.stripe_client import StripeError, sign_webhook_payload

PASSWORD = "tajnehaslo"
WEBHOOK_SECRET = "whsec_test_billing"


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
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    bare = client.get("/api/billing/config")
    assert bare.status_code == 200
    body = bare.json()
    assert body["stripe_enabled"] is False
    assert body["currency"] == "PLN"
    assert body["first_month_price_pln"] == 199
    assert body["regular_price_pln"] == 299
    assert body["authenticated"] is False
    assert "aktywacji" in body["payments_note"]

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    enabled = client.get("/api/billing/config")
    assert enabled.json()["stripe_enabled"] is True
    assert enabled.json()["payments_mode"] == "live"


def test_billing_config_promo_eligibility_before_and_after_payment(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    _register(client, "test-bill-promo@example.com")
    before = client.get("/api/billing/config")
    assert before.status_code == 200
    payload = before.json()
    assert payload["authenticated"] is True
    assert payload["eligible_for_first_month_promo"] is True
    assert payload["has_stripe_customer"] is False
    assert payload["has_active_subscription"] is False
    assert payload["billing_status"] in {"trial", None} or payload["billing_status"] == "trial"

    with connect() as conn:
        conn.execute(
            """
            UPDATE users
            SET has_used_first_month_promo = TRUE,
                billing_status = 'active',
                billing_mode = 'onetime_30d',
                paid_until = NOW() + INTERVAL '30 days',
                stripe_customer_id = 'cus_promo_used'
            WHERE email = %s
            """,
            ("test-bill-promo@example.com",),
        )
        conn.commit()
    after = client.get("/api/billing/config").json()
    assert after["eligible_for_first_month_promo"] is False
    assert after["has_stripe_customer"] is True
    assert after["billing_status"] == "active"
    assert after["paid_until"]


def test_checkout_requires_login(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    response = client.post("/api/billing/checkout", json={"mode": "subscription"})
    assert response.status_code == 401
    assert "zalogować" in response.json()["detail"]


def test_checkout_subscription_uses_card_tax_id_and_inline_price(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.delenv("STRIPE_PRICE_ID_MONTHLY", raising=False)
    monkeypatch.delenv("STRIPE_FIRST_MONTH_COUPON_ID", raising=False)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://radargruntow.pl")
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    calls = _stub_stripe(monkeypatch)
    _register(client, "test-bill-sub@example.com")

    response = client.post("/api/billing/checkout", json={"mode": "subscription"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["checkout_url"] == "https://checkout.stripe.test/session"
    assert body["session_id"] == "cs_test_sub"

    checkout = _last_call(calls, "/v1/checkout/sessions")
    data = checkout["data"]
    assert data["mode"] == "subscription"
    assert data["payment_method_types"] == ["card"]
    assert data["locale"] == "pl"
    assert data["tax_id_collection"] == {"enabled": True}
    assert data["billing_address_collection"] == "auto"
    assert data["customer_update"] == {"address": "auto", "name": "auto"}
    assert data["success_url"] == "https://radargruntow.pl/?payment=success&session_id={CHECKOUT_SESSION_ID}"
    assert data["cancel_url"] == "https://radargruntow.pl/?payment=cancelled"
    assert data["metadata"]["billing_mode"] == "subscription"
    assert data["metadata"]["is_first_month_promo"] == "true"
    assert data["line_items"][0]["price_data"]["currency"] == "pln"
    assert data["line_items"][0]["price_data"]["unit_amount"] == 29900
    assert data["line_items"][0]["price_data"]["recurring"]["interval"] == "month"
    assert data["discounts"][0]["coupon"] == "radar_first_month_100zl"
    with connect() as conn:
        row = conn.execute(
            "SELECT stripe_customer_id FROM users WHERE email = %s",
            ("test-bill-sub@example.com",),
        ).fetchone()
    assert row["stripe_customer_id"] == "cus_test_1"


def test_checkout_subscription_uses_configured_price_and_coupon(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setenv("STRIPE_PRICE_ID_MONTHLY", "price_monthly_299")
    monkeypatch.setenv("STRIPE_FIRST_MONTH_COUPON_ID", "coupon_first_100")
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    calls = _stub_stripe(monkeypatch)
    _register(client, "test-bill-priceid@example.com")
    response = client.post("/api/billing/checkout", json={"mode": "subscription"})
    assert response.status_code == 200, response.text
    data = _last_call(calls, "/v1/checkout/sessions")["data"]
    assert data["line_items"][0]["price"] == "price_monthly_299"
    assert "price_data" not in data["line_items"][0]
    assert data["discounts"][0]["coupon"] == "coupon_first_100"


def test_checkout_onetime_blik_p24_card_promo_then_regular(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    calls = _stub_stripe(monkeypatch)
    _register(client, "test-bill-once@example.com")

    promo = client.post("/api/billing/checkout", json={"mode": "onetime_30d"})
    assert promo.status_code == 200, promo.text
    data = _last_call(calls, "/v1/checkout/sessions")["data"]
    assert data["mode"] == "payment"
    assert data["payment_method_types"] == ["blik", "p24", "card"]
    assert data["tax_id_collection"]["enabled"] is True
    assert data["line_items"][0]["price_data"]["unit_amount"] == 19900
    assert data["line_items"][0]["price_data"]["currency"] == "pln"
    assert data["metadata"]["billing_mode"] == "onetime_30d"
    assert data["metadata"]["is_first_month_promo"] == "true"

    with connect() as conn:
        conn.execute(
            """
            UPDATE users
            SET has_used_first_month_promo = TRUE, paid_until = NOW() + INTERVAL '5 days'
            WHERE email = %s
            """,
            ("test-bill-once@example.com",),
        )
        conn.execute(
            "UPDATE subscribers SET promo_used = TRUE WHERE email = %s",
            ("test-bill-once@example.com",),
        )
        conn.commit()

    regular = client.post("/api/billing/checkout", json={"mode": "onetime_30d"})
    assert regular.status_code == 200, regular.text
    data = _last_call(calls, "/v1/checkout/sessions")["data"]
    assert data["line_items"][0]["price_data"]["unit_amount"] == 29900
    assert data["metadata"]["is_first_month_promo"] == "false"


def test_portal_requires_login_customer_and_returns_url(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    logged_out = client.post("/api/billing/portal")
    assert logged_out.status_code == 401

    _register(client, "test-bill-portal@example.com")
    missing = client.post("/api/billing/portal")
    assert missing.status_code == 400
    assert "klienta płatności" in missing.json()["detail"]

    _stub_stripe(monkeypatch)
    with connect() as conn:
        conn.execute(
            "UPDATE users SET stripe_customer_id = %s WHERE email = %s",
            ("cus_portal", "test-bill-portal@example.com"),
        )
        conn.commit()
    opened = client.post("/api/billing/portal")
    assert opened.status_code == 200, opened.text
    assert opened.json()["portal_url"] == "https://billing.stripe.test/portal"


def test_webhook_rejects_invalid_signature(client, monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    payload = json.dumps({"id": "evt_bad", "type": "invoice.paid", "data": {"object": {}}}).encode()
    missing = client.post("/api/billing/webhook", content=payload)
    assert missing.status_code == 400
    bad = client.post(
        "/api/billing/webhook",
        content=payload,
        headers={"Stripe-Signature": "t=1,v1=deadbeef"},
    )
    assert bad.status_code == 400


def test_webhook_onetime_checkout_extends_access_and_sends_email(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    sent = []
    monkeypatch.setattr(
        "app.billing.send_payment_confirmation_email",
        lambda to, **kwargs: sent.append({"to": to, **kwargs}) or {"ok": True},
    )
    _register(client, "test-bill-hook@example.com")
    user_id = _user_id("test-bill-hook@example.com")
    event = _checkout_event(
        "evt_once_1",
        "checkout.session.completed",
        session_id="cs_once_1",
        user_id=user_id,
        mode="onetime_30d",
        payment_status="paid",
        promo=True,
        amount=19900,
    )
    first = _post_webhook(client, event)
    assert first.status_code == 200, first.text
    assert first.json()["duplicate"] is False
    with connect() as conn:
        user = conn.execute(
            """
            SELECT billing_status, billing_mode, paid_until, has_used_first_month_promo, stripe_customer_id
            FROM users WHERE id = %s
            """,
            (user_id,),
        ).fetchone()
        subscriber = conn.execute(
            "SELECT plan_code, promo_used, paid_ends_at FROM subscribers WHERE user_id = %s",
            (user_id,),
        ).fetchone()
    assert user["billing_status"] == "active"
    assert user["billing_mode"] == "onetime_30d"
    assert user["has_used_first_month_promo"] is True
    assert user["paid_until"] is not None
    assert subscriber["promo_used"] is True
    assert subscriber["plan_code"] == "promo"
    assert subscriber["paid_ends_at"] is not None
    assert sent and sent[0]["to"] == "test-bill-hook@example.com"
    assert sent[0]["mode"] == "onetime_30d"

    again = _post_webhook(client, event)
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    with connect() as conn:
        again_user = conn.execute(
            "SELECT paid_until FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
        events = conn.execute(
            "SELECT COUNT(*) AS n FROM stripe_webhook_events WHERE event_id = %s",
            ("evt_once_1",),
        ).fetchone()
    assert again_user["paid_until"] == user["paid_until"]
    assert events["n"] == 1
    assert len(sent) == 1

    status = client.get("/api/subscription")
    assert status.status_code == 200
    assert status.json()["plan"]["active"] is True
    assert status.json()["plan"]["alerts_enabled"] is True


def test_webhook_async_p24_and_unpaid_completed_does_not_activate(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.billing.send_payment_confirmation_email", lambda to, **kwargs: {"ok": True})
    _register(client, "test-bill-p24@example.com")
    user_id = _user_id("test-bill-p24@example.com")
    pending = _checkout_event(
        "evt_p24_pending",
        "checkout.session.completed",
        session_id="cs_p24_1",
        user_id=user_id,
        mode="onetime_30d",
        payment_status="unpaid",
        promo=True,
        amount=19900,
    )
    waited = _post_webhook(client, pending)
    assert waited.status_code == 200
    with connect() as conn:
        before = conn.execute(
            "SELECT paid_until, billing_status FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
    assert before["paid_until"] is None

    paid = _checkout_event(
        "evt_p24_paid",
        "checkout.session.async_payment_succeeded",
        session_id="cs_p24_1",
        user_id=user_id,
        mode="onetime_30d",
        payment_status="paid",
        promo=True,
        amount=19900,
    )
    done = _post_webhook(client, paid)
    assert done.status_code == 200, done.text
    with connect() as conn:
        after = conn.execute(
            "SELECT paid_until, billing_mode, billing_status FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
    assert after["paid_until"] is not None
    assert after["billing_mode"] == "onetime_30d"
    assert after["billing_status"] == "active"

    replay = _checkout_event(
        "evt_p24_paid_again",
        "checkout.session.completed",
        session_id="cs_p24_1",
        user_id=user_id,
        mode="onetime_30d",
        payment_status="paid",
        promo=True,
        amount=19900,
    )
    second = _post_webhook(client, replay)
    assert second.status_code == 200
    with connect() as conn:
        replayed = conn.execute(
            "SELECT paid_until FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
    assert replayed["paid_until"] == after["paid_until"]


def test_webhook_subscription_checkout_invoice_and_deleted(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    sent = []
    monkeypatch.setattr(
        "app.billing.send_payment_confirmation_email",
        lambda to, **kwargs: sent.append(to) or {"ok": True},
    )
    period_end = int((datetime.now(timezone.utc) + timedelta(days=30)).timestamp())
    later_end = int((datetime.now(timezone.utc) + timedelta(days=60)).timestamp())

    def fake_stripe(method, path, data=None):
        if method == "GET" and path.startswith("/v1/subscriptions/"):
            return {"id": "sub_123", "current_period_end": period_end, "status": "active"}
        raise StripeError("unexpected", status_code=500)

    monkeypatch.setattr("app.billing.stripe_request", fake_stripe)
    _register(client, "test-bill-recurring@example.com")
    user_id = _user_id("test-bill-recurring@example.com")
    with connect() as conn:
        conn.execute(
            "UPDATE users SET stripe_customer_id = %s WHERE id = %s",
            ("cus_recurring", user_id),
        )
        conn.commit()

    checkout = _checkout_event(
        "evt_sub_checkout",
        "checkout.session.completed",
        session_id="cs_sub_1",
        user_id=user_id,
        mode="subscription",
        payment_status="paid",
        promo=True,
        amount=19900,
        customer="cus_recurring",
        subscription="sub_123",
        checkout_mode="subscription",
    )
    created = _post_webhook(client, checkout)
    assert created.status_code == 200, created.text
    with connect() as conn:
        user = conn.execute(
            """
            SELECT billing_status, billing_mode, stripe_subscription_id, paid_until, has_used_first_month_promo
            FROM users WHERE id = %s
            """,
            (user_id,),
        ).fetchone()
    assert user["billing_mode"] == "subscription"
    assert user["billing_status"] == "active"
    assert user["stripe_subscription_id"] == "sub_123"
    assert user["has_used_first_month_promo"] is True
    assert sent == ["test-bill-recurring@example.com"]

    invoice = {
        "id": "evt_invoice_paid",
        "type": "invoice.paid",
        "data": {
            "object": {
                "id": "in_123",
                "customer": "cus_recurring",
                "subscription": "sub_123",
                "billing_reason": "subscription_cycle",
                "period_end": later_end,
                "lines": {"data": [{"period": {"end": later_end}}]},
            }
        },
    }
    paid = _post_webhook(client, invoice)
    assert paid.status_code == 200, paid.text
    with connect() as conn:
        renewed = conn.execute(
            "SELECT billing_status, paid_until FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
        subscriber = conn.execute(
            "SELECT plan_code, paid_ends_at FROM subscribers WHERE user_id = %s",
            (user_id,),
        ).fetchone()
    assert renewed["billing_status"] == "active"
    assert renewed["paid_until"] > user["paid_until"]
    assert subscriber["plan_code"] == "regular"

    failed = {
        "id": "evt_invoice_failed",
        "type": "invoice.payment_failed",
        "data": {"object": {"id": "in_fail", "customer": "cus_recurring", "subscription": "sub_123"}},
    }
    fail_response = _post_webhook(client, failed)
    assert fail_response.status_code == 200
    with connect() as conn:
        past = conn.execute(
            "SELECT billing_status FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
    assert past["billing_status"] == "past_due"

    deleted = {
        "id": "evt_sub_deleted",
        "type": "customer.subscription.deleted",
        "data": {
            "object": {
                "id": "sub_123",
                "customer": "cus_recurring",
                "status": "canceled",
                "current_period_end": later_end,
                "metadata": {"user_id": str(user_id)},
            }
        },
    }
    gone = _post_webhook(client, deleted)
    assert gone.status_code == 200, gone.text
    with connect() as conn:
        canceled = conn.execute(
            "SELECT billing_status, paid_until FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
    assert canceled["billing_status"] == "canceled"
    assert canceled["paid_until"] is not None


def test_onetime_renewal_extends_from_current_paid_until(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.billing.send_payment_confirmation_email", lambda to, **kwargs: {"ok": True})
    _register(client, "test-bill-extend@example.com")
    user_id = _user_id("test-bill-extend@example.com")
    future = datetime.now(timezone.utc) + timedelta(days=10)
    with connect() as conn:
        conn.execute(
            """
            UPDATE users
            SET paid_until = %s, has_used_first_month_promo = TRUE, billing_status = 'active',
                billing_mode = 'onetime_30d', stripe_customer_id = 'cus_extend'
            WHERE id = %s
            """,
            (future, user_id),
        )
        conn.commit()
    event = _checkout_event(
        "evt_extend",
        "checkout.session.completed",
        session_id="cs_extend",
        user_id=user_id,
        mode="onetime_30d",
        payment_status="paid",
        promo=False,
        amount=29900,
        customer="cus_extend",
    )
    response = _post_webhook(client, event)
    assert response.status_code == 200, response.text
    with connect() as conn:
        row = conn.execute("SELECT paid_until FROM users WHERE id = %s", (user_id,)).fetchone()
    paid_until = row["paid_until"]
    if paid_until.tzinfo is None:
        paid_until = paid_until.replace(tzinfo=timezone.utc)
    delta = paid_until - future
    assert timedelta(days=29) < delta < timedelta(days=31)


def test_payment_confirmation_email_is_impersonal(monkeypatch):
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    from app.email_service import send_payment_confirmation_email

    result = send_payment_confirmation_email(
        "osoba@example.com",
        mode="onetime_30d",
        paid_until=datetime(2026, 12, 31, tzinfo=timezone.utc),
        promo=True,
    )
    assert result["skipped"] is True


def _register(client, email):
    response = client.post(
        "/api/auth/register",
        json={"email": email, "password": PASSWORD, "accepted_terms": True},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _user_id(email: str) -> int:
    with connect() as conn:
        row = conn.execute("SELECT id FROM users WHERE email = %s", (email,)).fetchone()
    return int(row["id"])


def _stub_stripe(monkeypatch):
    calls = []

    def fake_stripe(method, path, data=None):
        calls.append({"method": method, "path": path, "data": data})
        if path == "/v1/customers":
            return {"id": "cus_test_1"}
        if path.startswith("/v1/coupons/") and method == "GET":
            raise StripeError("missing", status_code=404)
        if path == "/v1/coupons":
            return {"id": "radar_first_month_100zl"}
        if path == "/v1/checkout/sessions":
            return {"id": "cs_test_sub" if data and data.get("mode") == "subscription" else "cs_test_pay", "url": "https://checkout.stripe.test/session"}
        if path == "/v1/billing_portal/sessions":
            return {"url": "https://billing.stripe.test/portal"}
        if path.startswith("/v1/subscriptions/"):
            return {"id": path.rsplit("/", 1)[-1], "current_period_end": int(datetime.now(timezone.utc).timestamp()) + 86400 * 30}
        raise StripeError(f"unexpected {method} {path}", status_code=500)

    monkeypatch.setattr("app.billing.stripe_request", fake_stripe)
    return calls


def _last_call(calls, path):
    matched = [item for item in calls if item["path"] == path]
    assert matched, f"brak wywołania {path}"
    return matched[-1]


def _checkout_event(
    event_id,
    event_type,
    *,
    session_id,
    user_id,
    mode,
    payment_status,
    promo,
    amount,
    customer="cus_hook",
    subscription=None,
    checkout_mode=None,
):
    session = {
        "id": session_id,
        "object": "checkout.session",
        "mode": checkout_mode or ("subscription" if mode == "subscription" else "payment"),
        "payment_status": payment_status,
        "customer": customer,
        "subscription": subscription,
        "amount_total": amount,
        "client_reference_id": str(user_id),
        "metadata": {
            "user_id": str(user_id),
            "billing_mode": mode,
            "is_first_month_promo": "true" if promo else "false",
        },
    }
    return {"id": event_id, "type": event_type, "data": {"object": session}}


def _post_webhook(client, event):
    payload = json.dumps(event).encode("utf-8")
    signature = sign_webhook_payload(payload, WEBHOOK_SECRET)
    return client.post(
        "/api/billing/webhook",
        content=payload,
        headers={"Stripe-Signature": signature, "Content-Type": "application/json"},
    )


def _wipe():
    with connect() as conn:
        conn.execute("DELETE FROM stripe_webhook_events WHERE event_id LIKE 'evt_%'")
        conn.execute("DELETE FROM stripe_checkout_sessions WHERE session_id LIKE 'cs_%'")
        conn.execute("DELETE FROM users WHERE email LIKE 'test-%@example.com'")
        conn.execute("DELETE FROM subscribers WHERE email LIKE 'test-%@example.com'")
        conn.commit()
