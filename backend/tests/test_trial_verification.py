"""Weryfikacja e-maila, kanoniczny adres i ochrona okresu próbnego."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.email_identity import canonical_email, is_disposable_email
from app.identity import hash_secret
from app.main import app
from app.plans import plan_status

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


def test_canonical_email_rules():
    assert canonical_email("Jan.Kowalski+trial@Gmail.com") == "jankowalski@gmail.com"
    assert canonical_email("jan.kowalski@googlemail.com") == "jankowalski@gmail.com"
    assert canonical_email("Osoba+alias@Example.com") == "osoba@example.com"
    assert canonical_email("osoba@example.com") == "osoba@example.com"


def test_disposable_domain_is_recognized():
    assert is_disposable_email("ktos@mailinator.com") is True
    assert is_disposable_email("ktos@example.com") is False


def test_plan_without_trial_dates_is_free():
    status = plan_status({"plan_code": "free", "trial_started_at": None, "trial_ends_at": None})
    assert status["effective_plan"] == "free"
    assert status["trial_active"] is False


def test_register_stays_free_until_verification_and_token_is_hashed(client, monkeypatch):
    captured = {}
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr(
        "app.main.send_verification_email",
        lambda to, token: captured.update({"to": to, "token": token}) or {"ok": True},
    )
    created = client.post(
        "/api/auth/register",
        json={"email": "test-verify@example.com", "password": PASSWORD, "accepted_terms": True},
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["subscription"]["plan"]["effective_plan"] == "free"
    assert "Link aktywacyjny został wysłany" in body["message"]
    assert "Uruchomiono 7-dniowy" not in body["message"]
    assert captured["to"] == "test-verify@example.com"
    token = captured["token"]
    with connect() as conn:
        row = conn.execute(
            "SELECT token_hash, used_at, expires_at FROM email_verification_tokens WHERE token_hash = %s",
            (hash_secret(token),),
        ).fetchone()
        user = conn.execute(
            "SELECT email, canonical_email, email_verified_at FROM users WHERE email = %s",
            ("test-verify@example.com",),
        ).fetchone()
    assert row is not None
    assert row["token_hash"] != token
    assert row["used_at"] is None
    assert user["canonical_email"] == "test-verify@example.com"
    assert user["email_verified_at"] is None

    verified = client.post("/api/auth/verify-email", json={"token": token})
    assert verified.status_code == 200, verified.text
    assert verified.json()["message"] == "Adres e-mail został potwierdzony. Uruchomiono 7-dniowy okres próbny."
    assert verified.json()["subscription"]["plan"]["effective_plan"] == "trial"
    assert verified.json()["subscription"]["trial"]["days_remaining"] == 7

    reused = client.post("/api/auth/verify-email", json={"token": token})
    assert reused.status_code == 400
    assert "wykorzystany" in reused.json()["detail"]

    with connect() as conn:
        claim = conn.execute(
            "SELECT device_hash, ip_hash, canonical_email FROM trial_claims WHERE canonical_email = %s",
            ("test-verify@example.com",),
        ).fetchone()
    assert claim is not None
    assert claim["device_hash"]
    assert claim["ip_hash"]
    assert "127.0.0.1" not in (claim["ip_hash"] or "")
    assert "testclient" not in (claim["device_hash"] or "")


def test_gmail_alias_cannot_create_second_account(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    first = client.post(
        "/api/auth/register",
        json={"email": "Test.Alias@gmail.com", "password": PASSWORD, "accepted_terms": True},
    )
    assert first.status_code == 200, first.text
    second = client.post(
        "/api/auth/register",
        json={"email": "testalias+drugi@googlemail.com", "password": PASSWORD, "accepted_terms": True},
    )
    assert second.status_code == 409
    login = client.post(
        "/api/auth/login",
        json={"email": "Test.Alias@gmail.com", "password": PASSWORD},
    )
    assert login.status_code == 200


def test_disposable_email_can_register_but_trial_does_not_start(client, monkeypatch):
    captured = {}
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr(
        "app.main.send_verification_email",
        lambda to, token: captured.update({"token": token}) or {"ok": True},
    )
    created = client.post(
        "/api/auth/register",
        json={"email": "test-temp@mailinator.com", "password": PASSWORD, "accepted_terms": True},
    )
    assert created.status_code == 200, created.text
    assert "tymczasową pocztą" in created.json()["message"]
    assert created.json()["subscription"]["plan"]["effective_plan"] == "free"
    verified = client.post("/api/auth/verify-email", json={"token": captured["token"]})
    assert verified.status_code == 200, verified.text
    assert "tymczasową pocztą" in verified.json()["message"]
    assert verified.json()["subscription"]["plan"]["effective_plan"] == "free"
    assert verified.json()["subscription"]["trial"]["active"] is False


def test_second_trial_from_same_browser_or_ip_stays_free(client, monkeypatch):
    tokens = {}
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr(
        "app.main.send_verification_email",
        lambda to, token: tokens.update({to: token}) or {"ok": True},
    )
    headers = {"CF-Connecting-IP": "203.0.113.40"}
    first = client.post(
        "/api/auth/register",
        json={"email": "test-first@example.com", "password": PASSWORD, "accepted_terms": True},
        headers=headers,
    )
    assert first.status_code == 200, first.text
    device = first.cookies.get("rg_device")
    assert device
    verified = client.post(
        "/api/auth/verify-email",
        json={"token": tokens["test-first@example.com"]},
        headers=headers,
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["subscription"]["trial"]["active"] is True

    client.post("/api/auth/logout")
    second = client.post(
        "/api/auth/register",
        json={
            "email": "test-second@example.com",
            "password": PASSWORD,
            "accepted_terms": True,
            "device_id": device,
        },
        headers=headers,
    )
    assert second.status_code == 200, second.text
    blocked = client.post(
        "/api/auth/verify-email",
        json={"token": tokens["test-second@example.com"]},
        headers=headers,
    )
    assert blocked.status_code == 200, blocked.text
    assert "już wykorzystany" in blocked.json()["message"]
    assert blocked.json()["subscription"]["plan"]["effective_plan"] == "free"


def test_resend_verification_is_limited(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    created = client.post(
        "/api/auth/register",
        json={"email": "test-resend@example.com", "password": PASSWORD, "accepted_terms": True},
    )
    assert created.status_code == 200, created.text
    too_soon = client.post("/api/auth/resend-verification")
    assert too_soon.status_code == 429
    with connect() as conn:
        conn.execute(
            "UPDATE users SET email_verification_sent_at = %s WHERE email = %s",
            (datetime.now(timezone.utc) - timedelta(minutes=2), "test-resend@example.com"),
        )
        conn.commit()
    resent = client.post("/api/auth/resend-verification")
    assert resent.status_code == 200, resent.text
    assert resent.json()["message"] == "Link aktywacyjny został wysłany."


def test_expired_verification_token_is_rejected(client, monkeypatch):
    captured = {}
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr(
        "app.main.send_verification_email",
        lambda to, token: captured.update({"token": token}) or {"ok": True},
    )
    client.post(
        "/api/auth/register",
        json={"email": "test-expired-link@example.com", "password": PASSWORD, "accepted_terms": True},
    )
    with connect() as conn:
        conn.execute(
            "UPDATE email_verification_tokens SET expires_at = %s WHERE token_hash = %s",
            (datetime.now(timezone.utc) - timedelta(minutes=1), hash_secret(captured["token"])),
        )
        conn.commit()
    expired = client.post("/api/auth/verify-email", json={"token": captured["token"]})
    assert expired.status_code == 400
    assert "wygasł" in expired.json()["detail"]


def test_existing_account_is_treated_as_verified_once(client):
    with connect() as conn:
        conn.execute("DELETE FROM schema_migrations WHERE name = %s", ("email_verification_existing",))
        conn.execute(
            """
            INSERT INTO users (email, password_hash, accepted_terms_at, billing_status, email_verified_at)
            VALUES ('test-existing@example.com', 'scrypt$1', NOW(), 'comp', NULL)
            """
        )
        conn.commit()
    init_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT email_verified_at, billing_status FROM users WHERE email = %s",
            ("test-existing@example.com",),
        ).fetchone()
        conn.execute(
            """
            INSERT INTO users (email, canonical_email, password_hash, accepted_terms_at, billing_status)
            VALUES ('test-later@example.com', 'test-later@example.com', 'scrypt$1', NOW(), 'free')
            """
        )
        conn.commit()
    init_db()
    with connect() as conn:
        later = conn.execute(
            "SELECT email_verified_at FROM users WHERE email = %s",
            ("test-later@example.com",),
        ).fetchone()
    assert row["email_verified_at"] is not None
    assert row["billing_status"] == "comp"
    assert later["email_verified_at"] is None


def _wipe():
    with connect() as conn:
        conn.execute(
            """
            DELETE FROM trial_claims
            WHERE canonical_email LIKE 'test-%@example.com'
               OR canonical_email LIKE 'test-%@gmail.com'
               OR canonical_email LIKE 'test-%@mailinator.com'
               OR canonical_email = 'testalias@gmail.com'
            """
        )
        conn.execute(
            """
            DELETE FROM users
            WHERE email LIKE 'test-%@example.com'
               OR email LIKE 'test-%@gmail.com'
               OR email LIKE 'test-%@mailinator.com'
               OR email LIKE 'test.alias@gmail.com'
            """
        )
        conn.execute(
            """
            DELETE FROM subscribers
            WHERE email LIKE 'test-%@example.com'
               OR email LIKE 'test-%@gmail.com'
               OR email LIKE 'test-%@mailinator.com'
               OR email LIKE 'test.alias@gmail.com'
            """
        )
        conn.commit()
