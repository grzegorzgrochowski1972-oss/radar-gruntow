"""Konta, sesje, reset hasła i powiązanie z trialem."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.identity import hash_secret
from app.main import app

PASSWORD = "tajnehaslo"


@pytest.fixture
def client():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")
    _wipe_auth_rows()
    test_client = TestClient(app)
    yield test_client
    _wipe_auth_rows()


def test_register_requires_terms_and_password_length(client):
    missing_terms = client.post(
        "/api/auth/register",
        json={"email": "test-auth@example.com", "password": PASSWORD, "accepted_terms": False},
    )
    assert missing_terms.status_code == 400
    assert "Regulaminu" in missing_terms.json()["detail"]

    short = client.post(
        "/api/auth/register",
        json={"email": "test-auth@example.com", "password": "krotkie", "accepted_terms": True},
    )
    assert short.status_code == 400
    assert "8 znaków" in short.json()["detail"]


def test_register_creates_trial_session_cookie_and_blocks_duplicate(client, monkeypatch):
    sent = []
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: sent.append(to) or {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})

    created = client.post(
        "/api/auth/register",
        json={"email": "Test-Auth@Example.com", "password": PASSWORD, "accepted_terms": True},
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["ok"] is True
    assert body["user"]["email"] == "test-auth@example.com"
    assert body["user"]["email_verified"] is False
    assert body["subscription"]["trial"]["active"] is False
    assert body["subscription"]["plan"]["plan_code"] == "free"
    assert "Link aktywacyjny został wysłany" in body["message"]
    cookie = created.headers.get("set-cookie", "")
    assert "rg_session=" in cookie
    assert "HttpOnly" in cookie
    assert "samesite=lax" in cookie.lower()
    assert "Secure" not in cookie
    assert sent == ["test-auth@example.com"]

    with connect() as conn:
        user = conn.execute(
            "SELECT email, password_hash, accepted_terms_at, is_active FROM users WHERE LOWER(email) = %s",
            ("test-auth@example.com",),
        ).fetchone()
        subscriber = conn.execute(
            "SELECT email, user_id, trial_ends_at FROM subscribers WHERE LOWER(email) = %s",
            ("test-auth@example.com",),
        ).fetchone()
        sessions = conn.execute("SELECT token_hash FROM user_sessions").fetchall()
    assert user["email"] == "test-auth@example.com"
    assert user["password_hash"].startswith("scrypt$")
    assert user["password_hash"] != PASSWORD
    assert user["accepted_terms_at"] is not None
    assert user["is_active"] is True
    assert subscriber["user_id"] is not None
    assert subscriber["trial_ends_at"] is None
    assert sessions
    assert sessions[0]["token_hash"] != created.cookies.get("rg_session")

    duplicate = client.post(
        "/api/auth/register",
        json={"email": "test-auth@example.com", "password": PASSWORD, "accepted_terms": True},
    )
    assert duplicate.status_code == 409


def test_register_links_existing_subscriber_without_resetting_trial(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True, "sent": False})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    saved = client.post(
        "/api/subscribers",
        json={"email": "Test-Link@Example.com", "discount_threshold_pct": 25, "area": "Grójec"},
    )
    assert saved.status_code == 200
    with connect() as conn:
        before = conn.execute(
            "SELECT id, trial_started_at, trial_ends_at FROM subscribers WHERE email = %s",
            ("test-link@example.com",),
        ).fetchone()

    created = client.post(
        "/api/auth/register",
        json={"email": "TEST-LINK@example.com", "password": PASSWORD, "accepted_terms": True},
    )
    assert created.status_code == 200, created.text
    with connect() as conn:
        after = conn.execute(
            "SELECT id, user_id, trial_started_at, trial_ends_at, discount_threshold_pct FROM subscribers WHERE LOWER(email) = %s",
            ("test-link@example.com",),
        ).fetchone()
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM subscribers WHERE LOWER(email) = %s",
            ("test-link@example.com",),
        ).fetchone()
    assert count["n"] == 1
    assert after["id"] == before["id"]
    assert after["user_id"] is not None
    assert after["trial_started_at"] == before["trial_started_at"]
    assert after["trial_ends_at"] == before["trial_ends_at"]
    assert float(after["discount_threshold_pct"]) == 25


def test_login_me_logout_and_invalid_credentials(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    client.post(
        "/api/auth/register",
        json={"email": "test-login@example.com", "password": PASSWORD, "accepted_terms": True},
    )
    client.post("/api/auth/logout")

    bad = client.post(
        "/api/auth/login",
        json={"email": "test-login@example.com", "password": "zle-haslo"},
    )
    assert bad.status_code == 401

    missing = client.get("/api/auth/me")
    assert missing.status_code == 401

    logged = client.post(
        "/api/auth/login",
        json={"email": "Test-Login@example.com", "password": PASSWORD},
    )
    assert logged.status_code == 200
    assert "rg_session=" in logged.headers.get("set-cookie", "")

    me = client.get("/api/auth/me")
    assert me.status_code == 200
    payload = me.json()
    assert payload["authenticated"] is True
    assert payload["user"]["email"] == "test-login@example.com"
    assert payload["plan"]["plan_code"] == "free"
    assert payload["telegram"]["linked"] is False

    subscription = client.get("/api/subscription")
    assert subscription.status_code == 200
    assert subscription.json()["plan"]["plan_code"] == "free"

    out = client.post("/api/auth/logout")
    assert out.status_code == 200
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/subscription").status_code == 401


def test_session_cookie_is_secure_behind_https_proxy(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    created = client.post(
        "/api/auth/register",
        json={"email": "test-secure@example.com", "password": PASSWORD, "accepted_terms": True},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert created.status_code == 200
    cookie = created.headers.get("set-cookie", "")
    assert "Secure" in cookie


def test_forgot_and_reset_password_are_single_use_and_drop_sessions(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    captured = {}

    def fake_reset(to, token):
        captured["to"] = to
        captured["token"] = token
        return {"ok": True, "sent": True}

    monkeypatch.setattr("app.main.send_password_reset_email", fake_reset)

    unknown = client.post("/api/auth/forgot-password", json={"email": "test-missing@example.com"})
    assert unknown.status_code == 200
    assert unknown.json()["message"] == (
        "Jeśli konto z tym adresem istnieje, link do zmiany hasła został wysłany."
    )
    assert "token" not in captured

    client.post(
        "/api/auth/register",
        json={"email": "test-reset@example.com", "password": PASSWORD, "accepted_terms": True},
    )
    assert client.get("/api/auth/me").status_code == 200

    forgot = client.post("/api/auth/forgot-password", json={"email": "test-reset@example.com"})
    assert forgot.status_code == 200
    assert forgot.json()["message"] == unknown.json()["message"]
    assert captured["to"] == "test-reset@example.com"
    token = captured["token"]
    assert token
    with connect() as conn:
        row = conn.execute(
            "SELECT token_hash, used_at FROM password_reset_tokens WHERE token_hash = %s",
            (hash_secret(token),),
        ).fetchone()
    assert row is not None
    assert row["token_hash"] != token
    assert row["used_at"] is None

    bad = client.post("/api/auth/reset-password", json={"token": "x" * 20, "password": "nowehaslo1"})
    assert bad.status_code == 400

    reset = client.post("/api/auth/reset-password", json={"token": token, "password": "nowehaslo1"})
    assert reset.status_code == 200
    assert "zmienione" in reset.json()["message"]
    assert client.get("/api/auth/me").status_code == 401

    reused = client.post("/api/auth/reset-password", json={"token": token, "password": "kolejnehaslo"})
    assert reused.status_code == 400

    old_login = client.post(
        "/api/auth/login",
        json={"email": "test-reset@example.com", "password": PASSWORD},
    )
    assert old_login.status_code == 401
    new_login = client.post(
        "/api/auth/login",
        json={"email": "test-reset@example.com", "password": "nowehaslo1"},
    )
    assert new_login.status_code == 200


def test_expired_reset_token_is_rejected(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    captured = {}
    monkeypatch.setattr(
        "app.main.send_password_reset_email",
        lambda to, token: captured.update({"token": token}) or {"ok": True},
    )
    client.post(
        "/api/auth/register",
        json={"email": "test-expired@example.com", "password": PASSWORD, "accepted_terms": True},
    )
    client.post("/api/auth/forgot-password", json={"email": "test-expired@example.com"})
    token = captured["token"]
    with connect() as conn:
        conn.execute(
            "UPDATE password_reset_tokens SET expires_at = %s WHERE token_hash = %s",
            (datetime.now(timezone.utc) - timedelta(minutes=1), hash_secret(token)),
        )
        conn.commit()
    expired = client.post("/api/auth/reset-password", json={"token": token, "password": "nowehaslo1"})
    assert expired.status_code == 400
    assert "wygasł" in expired.json()["detail"]


def test_logged_in_listing_is_bound_to_subscriber(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    client.post(
        "/api/auth/register",
        json={"email": "test-listing@example.com", "password": PASSWORD, "accepted_terms": True},
    )
    saved = client.post(
        "/api/listings",
        json={
            "title": "TEST_AUTH listing",
            "price_pln": 80000,
            "area_m2": 1000,
            "seller_type": "prywatne",
            "raw_excerpt": "TEST_AUTH",
        },
    )
    assert saved.status_code == 200
    with connect() as conn:
        row = conn.execute(
            """
            SELECT l.subscriber_id, s.email
            FROM private_listings l
            JOIN subscribers s ON s.id = l.subscriber_id
            WHERE l.title = %s
            """,
            ("TEST_AUTH listing",),
        ).fetchone()
    assert row is not None
    assert row["email"] == "test-listing@example.com"


def _wipe_auth_rows():
    with connect() as conn:
        conn.execute("DELETE FROM private_listings WHERE title LIKE 'TEST_%' OR raw_excerpt LIKE 'TEST_%'")
        conn.execute("DELETE FROM users WHERE email LIKE 'test-%@example.com'")
        conn.execute("DELETE FROM subscribers WHERE email LIKE 'test-%@example.com'")
        conn.commit()
