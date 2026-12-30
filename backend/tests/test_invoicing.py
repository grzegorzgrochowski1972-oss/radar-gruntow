"""Faktury Fakturownia: firma, osoba prywatna, idempotencja, brak env i ponowienie."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from app.db import connect, get_invoice_by_payment, init_db
from app.invoicing import on_payment_completed, process_invoice, retry_failed_invoices
from app.main import app

PASSWORD = "tajnehaslo"
API_KEY = "97a55694-5478-43b5-b406-fb49ebfdd2b5"
SIGNATURE_KEY = "b305b996-bca5-4404-a0b7-2ccea3d2b64b"
FAKE_TOKEN = "test-fakturownia-token-secret"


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


def test_company_buyer_invoice_payload_and_email(client, monkeypatch):
    captured = _enable_paynow_and_fakturownia(monkeypatch)
    monkeypatch.setattr(
        "app.billing.create_payment",
        lambda **kwargs: {
            "redirect_url": "https://paywall.sandbox.paynow.pl/TEST-PAY",
            "payment_id": "NOLV-8F9-08K-INV",
            "status": "NEW",
        },
    )
    monkeypatch.setattr("app.billing.send_payment_confirmation_email", lambda *args, **kwargs: {"ok": True})
    _register(client, "test-inv-company@example.com")
    checkout = client.post(
        "/api/billing/checkout",
        json={
            "product_code": "inwestor_month",
            "invoice": {
                "company": True,
                "nip": "5252445767",
                "company_name": "Nabywca Sp. z o.o.",
                "address": "ul. Prosta 1, 00-001 Warszawa",
            },
        },
    )
    assert checkout.status_code == 200, checkout.text
    order_id = checkout.json()["order_id"]
    _confirm(client, order_id, "NOLV-8F9-08K-INV")

    invoice = get_invoice_by_payment(order_id)
    assert invoice is not None
    assert invoice["status"] == "sent"
    assert invoice["number"] == "FV/1/2026"
    assert invoice["fakturownia_id"] == 501
    assert invoice["pdf_url"] == "https://ewa-grochowska.fakturownia.pl/invoice/tok501.pdf"

    create_calls = [item for item in captured if item["path"] == "/invoices.json" and item["method"] == "POST"]
    assert len(create_calls) == 1
    body = create_calls[0]["json"]["invoice"]
    assert body["kind"] == "vat"
    assert body["buyer_company"] is True
    assert body["buyer_name"] == "Nabywca Sp. z o.o."
    assert body["buyer_tax_no"] == "5252445767"
    assert body["buyer_street"] == "ul. Prosta 1"
    assert body["buyer_post_code"] == "00-001"
    assert body["buyer_city"] == "Warszawa"
    assert body["status"] == "paid"
    assert body["payment_type"] == "Paynow"
    assert body["positions"][0]["tax"] == 23
    assert body["positions"][0]["price_gross"] == 99
    assert body["positions"][0]["name"] == "Radar gruntów — plan Inwestor, 30 dni"
    assert body["seller_tax_no"] == "1230265748"
    assert "price_net" not in body["positions"][0]
    assert create_calls[0]["headers"]["Authorization"] == f"Bearer {FAKE_TOKEN}"
    assert "api_token=" not in create_calls[0]["url"]
    send_calls = [item for item in captured if "send_by_email" in item["path"]]
    assert len(send_calls) == 1

    config = client.get("/api/billing/config").json()
    assert config["invoices"][0]["number"] == "FV/1/2026"
    assert config["invoices"][0]["amount_pln"] == 99
    assert config["invoices"][0]["pdf_url"] == f"/api/invoices/{order_id}/pdf"


def test_private_buyer_invoice_uses_person_fields(client, monkeypatch):
    captured = _enable_paynow_and_fakturownia(monkeypatch)
    monkeypatch.setattr(
        "app.billing.create_payment",
        lambda **kwargs: {
            "redirect_url": "https://paywall.sandbox.paynow.pl/TEST-PAY",
            "payment_id": "NOLV-8F9-08K-PRIV",
            "status": "NEW",
        },
    )
    monkeypatch.setattr("app.billing.send_payment_confirmation_email", lambda *args, **kwargs: {"ok": True})
    _register(client, "test-inv-private@example.com")
    checkout = client.post(
        "/api/billing/checkout",
        json={
            "product_code": "start_year",
            "invoice": {
                "company": False,
                "name": "Jan Kowalski",
                "address": "ul. Polna 2, 05-500 Piaseczno",
            },
        },
    )
    assert checkout.status_code == 200, checkout.text
    order_id = checkout.json()["order_id"]
    _confirm(client, order_id, "NOLV-8F9-08K-PRIV")
    create_calls = [item for item in captured if item["path"] == "/invoices.json" and item["method"] == "POST"]
    body = create_calls[0]["json"]["invoice"]
    assert body["buyer_company"] is False
    assert body["buyer_name"] == "Jan Kowalski"
    assert body["buyer_email"] == "test-inv-private@example.com"
    assert body["buyer_tax_no_kind"] == "empty"
    assert "buyer_tax_no" not in body
    assert body["positions"][0]["name"] == "Radar gruntów — plan Start, rok"
    assert body["positions"][0]["price_gross"] == 490
    invoice = get_invoice_by_payment(order_id)
    assert invoice["status"] == "sent"


def test_invoice_is_not_created_twice_on_webhook_retry(client, monkeypatch):
    captured = _enable_paynow_and_fakturownia(monkeypatch)
    monkeypatch.setattr(
        "app.billing.create_payment",
        lambda **kwargs: {
            "redirect_url": "https://paywall.sandbox.paynow.pl/TEST-PAY",
            "payment_id": "NOLV-8F9-08K-DUP",
            "status": "NEW",
        },
    )
    monkeypatch.setattr("app.billing.send_payment_confirmation_email", lambda *args, **kwargs: {"ok": True})
    _register(client, "test-inv-dup@example.com")
    checkout = client.post(
        "/api/billing/checkout",
        json={
            "invoice": {
                "company": False,
                "name": "Anna Nowak",
                "address": "ul. Krótka 3, 05-503 Baszkówka",
            }
        },
    )
    order_id = checkout.json()["order_id"]
    _confirm(client, order_id, "NOLV-8F9-08K-DUP")
    _confirm(client, order_id, "NOLV-8F9-08K-DUP")
    process_invoice(order_id)
    on_payment_completed(
        {
            "external_id": order_id,
            "user_id": 1,
            "product_code": "inwestor_promo",
            "amount_brutto_pln": 49,
            "buyer": {"company": False, "name": "Anna Nowak", "address": "x", "email": "a@example.com"},
        }
    )
    create_calls = [item for item in captured if item["path"] == "/invoices.json" and item["method"] == "POST"]
    assert len(create_calls) == 1
    with connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM invoices WHERE payment_external_id = %s",
            (order_id,),
        ).fetchone()
    assert count["n"] == 1


def test_missing_fakturownia_env_skips_without_failing_payment(client, monkeypatch, caplog):
    monkeypatch.delenv("FAKTUROWNIA_DOMAIN", raising=False)
    monkeypatch.delenv("FAKTUROWNIA_API_TOKEN", raising=False)
    monkeypatch.setenv("PAYNOW_API_KEY", API_KEY)
    monkeypatch.setenv("PAYNOW_SIGNATURE_KEY", SIGNATURE_KEY)
    monkeypatch.setattr(
        "app.billing.create_payment",
        lambda **kwargs: {
            "redirect_url": "https://paywall.sandbox.paynow.pl/TEST-PAY",
            "payment_id": "NOLV-8F9-08K-ENV",
            "status": "NEW",
        },
    )
    monkeypatch.setattr("app.billing.send_payment_confirmation_email", lambda *args, **kwargs: {"ok": True})
    called = []

    class BoomClient:
        def __init__(self, timeout=None):
            called.append("http")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, *args, **kwargs):
            raise AssertionError("Fakturownia nie powinna być wołana bez konfiguracji")

    monkeypatch.setattr("app.fakturownia.httpx.Client", BoomClient)
    _register(client, "test-inv-env@example.com")
    checkout = client.post(
        "/api/billing/checkout",
        json={"invoice": {"name": "Ewa Test", "address": "ul. Testowa 1, 00-001 Warszawa"}},
    )
    order_id = checkout.json()["order_id"]
    with caplog.at_level("WARNING"):
        response = _webhook(
            client,
            {"paymentId": "NOLV-8F9-08K-ENV", "externalId": order_id, "status": "CONFIRMED"},
        )
    assert response.status_code == 200
    invoice = get_invoice_by_payment(order_id)
    assert invoice["status"] == "skipped"
    assert invoice["fakturownia_id"] is None
    assert called == []
    assert "FAKTUROWNIA_API_TOKEN" in caplog.text
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    config = client.get("/api/billing/config").json()
    assert config["billing_status"] == "active"


def test_api_error_then_retry_issues_invoice(client, monkeypatch):
    captured = _enable_paynow_and_fakturownia(monkeypatch, fail_create_once=True)
    monkeypatch.setattr(
        "app.billing.create_payment",
        lambda **kwargs: {
            "redirect_url": "https://paywall.sandbox.paynow.pl/TEST-PAY",
            "payment_id": "NOLV-8F9-08K-RTY",
            "status": "NEW",
        },
    )
    monkeypatch.setattr("app.billing.send_payment_confirmation_email", lambda *args, **kwargs: {"ok": True})
    _register(client, "test-inv-retry@example.com")
    checkout = client.post(
        "/api/billing/checkout",
        json={"invoice": {"name": "Piotr Retry", "address": "ul. Lipowa 8, 05-500 Piaseczno"}},
    )
    order_id = checkout.json()["order_id"]
    _confirm(client, order_id, "NOLV-8F9-08K-RTY")
    failed = get_invoice_by_payment(order_id)
    assert failed["status"] == "failed"
    assert failed["fakturownia_id"] is None
    retried = retry_failed_invoices()
    assert retried >= 1
    issued = get_invoice_by_payment(order_id)
    assert issued["status"] == "sent"
    assert issued["number"] == "FV/1/2026"
    create_calls = [item for item in captured if item["path"] == "/invoices.json" and item["method"] == "POST"]
    assert len(create_calls) == 2


def test_send_by_email_falls_back_to_resend(client, monkeypatch):
    _enable_paynow_and_fakturownia(monkeypatch, fail_email=True)
    mailed = []
    monkeypatch.setattr(
        "app.invoicing.send_invoice_email",
        lambda to, number, amount_pln, pdf_url: mailed.append((to, number, pdf_url)) or {"sent": True},
    )
    monkeypatch.setattr(
        "app.billing.create_payment",
        lambda **kwargs: {
            "redirect_url": "https://paywall.sandbox.paynow.pl/TEST-PAY",
            "payment_id": "NOLV-8F9-08K-MAIL",
            "status": "NEW",
        },
    )
    monkeypatch.setattr("app.billing.send_payment_confirmation_email", lambda *args, **kwargs: {"ok": True})
    _register(client, "test-inv-mail@example.com")
    checkout = client.post(
        "/api/billing/checkout",
        json={"invoice": {"name": "Mail Test", "address": "ul. Miodowa 1, 00-001 Warszawa"}},
    )
    order_id = checkout.json()["order_id"]
    _confirm(client, order_id, "NOLV-8F9-08K-MAIL")
    invoice = get_invoice_by_payment(order_id)
    assert invoice["status"] == "sent"
    assert invoice["email_status"] == "resend"
    assert mailed[0][0] == "test-inv-mail@example.com"
    assert mailed[0][2].endswith(".pdf")


def test_token_is_not_logged(client, monkeypatch, caplog):
    _enable_paynow_and_fakturownia(monkeypatch, fail_create_once=True)
    monkeypatch.setattr(
        "app.billing.create_payment",
        lambda **kwargs: {
            "redirect_url": "https://paywall.sandbox.paynow.pl/TEST-PAY",
            "payment_id": "NOLV-8F9-08K-LOG",
            "status": "NEW",
        },
    )
    monkeypatch.setattr("app.billing.send_payment_confirmation_email", lambda *args, **kwargs: {"ok": True})
    _register(client, "test-inv-log@example.com")
    checkout = client.post(
        "/api/billing/checkout",
        json={"invoice": {"name": "Log Test", "address": "ul. Cicha 1, 00-001 Warszawa"}},
    )
    order_id = checkout.json()["order_id"]
    with caplog.at_level("DEBUG"):
        _confirm(client, order_id, "NOLV-8F9-08K-LOG")
    assert FAKE_TOKEN not in caplog.text
    assert "Bearer" not in caplog.text


def _enable_paynow_and_fakturownia(monkeypatch, *, fail_create_once=False, fail_email=False):
    monkeypatch.setenv("PAYNOW_API_KEY", API_KEY)
    monkeypatch.setenv("PAYNOW_SIGNATURE_KEY", SIGNATURE_KEY)
    monkeypatch.setenv("PAYNOW_ENV", "sandbox")
    monkeypatch.setenv("FAKTUROWNIA_DOMAIN", "ewa-grochowska")
    monkeypatch.setenv("FAKTUROWNIA_API_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("LEGAL_NIP", "1230265748")
    monkeypatch.setenv("LEGAL_COMPANY_NAME", "Ewa Grochowska-Zalewska")
    monkeypatch.setenv("LEGAL_ADDRESS", "ul. Brzozowa 4, 05-503 Baszkówka")
    captured = []
    state = {"create_fails": 1 if fail_create_once else 0}

    class FakeResponse:
        def __init__(self, status_code, payload=None, content=b""):
            self.status_code = status_code
            self._payload = payload if payload is not None else {}
            self.content = content or json.dumps(self._payload).encode("utf-8")

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, timeout=None):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method, url, headers=None, json=None):
            path = url.split(".fakturownia.pl", 1)[-1]
            captured.append({"method": method, "url": url, "path": path.split("?")[0], "headers": headers or {}, "json": json})
            if method == "GET" and path.startswith("/invoices.json"):
                return FakeResponse(200, [])
            if method == "POST" and path.startswith("/invoices.json"):
                if state["create_fails"]:
                    state["create_fails"] -= 1
                    return FakeResponse(500, {"error": "temporary"})
                return FakeResponse(
                    201,
                    {
                        "id": 501,
                        "number": "FV/1/2026",
                        "token": "tok501",
                        "oid": (json or {}).get("invoice", {}).get("oid"),
                    },
                )
            if method == "POST" and "send_by_email" in path:
                if fail_email:
                    return FakeResponse(500, {"error": "mail"})
                return FakeResponse(200, {"status": "ok"})
            return FakeResponse(404, {})

        def get(self, url, headers=None):
            captured.append({"method": "GET", "url": url, "path": url, "headers": headers or {}, "json": None})
            return FakeResponse(200, {}, content=b"%PDF-fake")

    monkeypatch.setattr("app.fakturownia.httpx.Client", FakeClient)
    return captured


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
