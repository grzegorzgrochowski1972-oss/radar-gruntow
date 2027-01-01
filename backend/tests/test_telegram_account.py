from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

EMAILS = (
    "tg-profile@example.com",
    "tg-cached@example.com",
    "tg-test-msg@example.com",
)

from app.db import connect, init_db
from app.main import app
from app.telegram import (
    TEST_MESSAGE,
    handle_update,
    telegram_account_label,
    telegram_profile_from_chat,
    telegram_profile_from_message,
)


def _db_or_skip():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")


def _unlink_test_accounts():
    with connect() as conn:
        conn.execute(
            """
            UPDATE subscribers
            SET telegram_chat_id = NULL,
                telegram_linked_at = NULL,
                telegram_username = NULL,
                telegram_display_name = NULL,
                telegram_profile_fetched_at = NULL,
                telegram_test_sent_at = NULL
            WHERE email = ANY(%s)
            """,
            (list(EMAILS),),
        )
        conn.commit()


@pytest.fixture(autouse=True)
def _cleanup_telegram_accounts():
    try:
        init_db()
        _unlink_test_accounts()
    except Exception:
        pass
    yield
    try:
        _unlink_test_accounts()
    except Exception:
        pass


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _signup(client, email):
    response = client.post(
        "/api/subscribers",
        json={"email": email, "discount_threshold_pct": 30, "area": "powiat grójecki"},
    )
    assert response.status_code == 200, response.text
    from app.db import connect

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


class _Bot:
    def __init__(self):
        self.replies = []
        self.updates_called = False

    def send_message(self, chat_id, text):
        self.replies.append((chat_id, text))
        return {"message_id": len(self.replies)}

    def get_updates(self, *args, **kwargs):
        self.updates_called = True
        raise AssertionError("getUpdates nie może być wołane poza pętlą odbioru.")


def test_profile_label_uses_name_and_username():
    profile = telegram_profile_from_message(
        {"from": {"first_name": "Jan", "last_name": "Kowalski", "username": "janek"}}
    )
    assert profile == {"username": "janek", "display_name": "Jan Kowalski"}
    assert telegram_account_label("Jan Kowalski", "janek") == "Jan Kowalski (@janek)"
    assert telegram_account_label(None, "janek") == "@janek"
    assert telegram_profile_from_chat({"first_name": "Ewa", "username": "ewa_g"})["display_name"] == "Ewa"


def test_start_stores_telegram_profile_and_panel_shows_account(monkeypatch):
    _db_or_skip()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:test-token")
    monkeypatch.setenv("TELEGRAM_POLLING", "0")
    monkeypatch.setattr("app.main.bot_username", lambda: "RadarTestBot")
    client = TestClient(app)
    saved = _signup(client, "tg-profile@example.com")
    token = saved["access_token"]
    link = client.post("/api/telegram/link", headers=_auth(token))
    assert link.status_code == 200
    bot = _Bot()
    handle_update(
        {
            "update_id": 11,
            "message": {
                "text": f"/start {link.json()['code']}",
                "chat": {"id": 8801, "first_name": "Jan", "last_name": "Kowalski", "username": "janek"},
                "from": {"id": 8801, "first_name": "Jan", "last_name": "Kowalski", "username": "janek"},
            },
        },
        bot,
    )
    assert bot.updates_called is False
    view = client.get("/api/subscription", headers=_auth(token)).json()["telegram"]
    assert view["linked"] is True
    assert view["username"] == "janek"
    assert view["display_name"] == "Jan Kowalski"
    assert view["account_label"] == "Jan Kowalski (@janek)"
    assert view["message"] == "Powiązane konto Telegram: Jan Kowalski (@janek)"
    with connect() as conn:
        row = conn.execute(
            """
            SELECT telegram_chat_id, telegram_username, telegram_display_name
            FROM subscribers WHERE email = %s
            """,
            ("tg-profile@example.com",),
        ).fetchone()
    assert row["telegram_chat_id"] == 8801
    assert row["telegram_username"] == "janek"
    assert row["telegram_display_name"] == "Jan Kowalski"


def test_already_linked_chat_fetches_profile_once_via_get_chat(monkeypatch):
    _db_or_skip()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:test-token")
    monkeypatch.setenv("TELEGRAM_POLLING", "0")
    client = TestClient(app)
    saved = _signup(client, "tg-cached@example.com")
    token = saved["access_token"]
    with connect() as conn:
        conn.execute(
            """
            UPDATE subscribers
            SET telegram_chat_id = 8802,
                telegram_linked_at = NOW(),
                telegram_username = NULL,
                telegram_display_name = NULL,
                telegram_profile_fetched_at = NULL
            WHERE email = %s
            """,
            ("tg-cached@example.com",),
        )
        conn.commit()

    calls = {"n": 0}

    def fake_fetch(chat_id, client=None):
        calls["n"] += 1
        assert chat_id == 8802
        return {"username": "stary_czat", "display_name": "Ewa Nowak"}

    monkeypatch.setattr("app.main.fetch_linked_chat_profile", fake_fetch)
    first = client.get("/api/subscription", headers=_auth(token)).json()["telegram"]
    second = client.get("/api/subscription", headers=_auth(token)).json()["telegram"]
    assert calls["n"] == 1
    assert first["account_label"] == "Ewa Nowak (@stary_czat)"
    assert second["account_label"] == "Ewa Nowak (@stary_czat)"
    assert "getUpdates" not in str(first)


def test_telegram_test_message_is_rate_limited_and_unlink_clears_chat(monkeypatch):
    _db_or_skip()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:test-token")
    monkeypatch.setenv("TELEGRAM_POLLING", "0")
    sent = []

    def fake_deliver(chat_id, text):
        sent.append((chat_id, text))
        assert "123456:test-token" not in text
        return 5

    monkeypatch.setattr("app.main.deliver", fake_deliver)
    client = TestClient(app)
    saved = _signup(client, "tg-test-msg@example.com")
    token = saved["access_token"]
    blocked = client.post("/api/telegram/test", headers=_auth(token))
    assert blocked.status_code == 400

    with connect() as conn:
        conn.execute(
            """
            UPDATE subscribers
            SET telegram_chat_id = 8803,
                telegram_linked_at = NOW(),
                telegram_username = 'janek',
                telegram_display_name = 'Jan Kowalski',
                telegram_profile_fetched_at = NOW(),
                telegram_test_sent_at = NULL
            WHERE email = %s
            """,
            ("tg-test-msg@example.com",),
        )
        conn.commit()

    first = client.post("/api/telegram/test", headers=_auth(token))
    assert first.status_code == 200
    assert first.json()["message"] == "Wiadomość testowa została wysłana na powiązany czat."
    assert sent == [(8803, TEST_MESSAGE)]
    again = client.post("/api/telegram/test", headers=_auth(token))
    assert again.status_code == 429
    assert len(sent) == 1

    with connect() as conn:
        conn.execute(
            "UPDATE subscribers SET telegram_test_sent_at = %s WHERE email = %s",
            (datetime.now(timezone.utc) - timedelta(seconds=61), "tg-test-msg@example.com"),
        )
        conn.commit()
    later = client.post("/api/telegram/test", headers=_auth(token))
    assert later.status_code == 200
    assert len(sent) == 2

    unlinked = client.post("/api/telegram/unlink", headers=_auth(token))
    assert unlinked.status_code == 200
    assert unlinked.json()["linked"] is False
    view = client.get("/api/subscription", headers=_auth(token)).json()["telegram"]
    assert view["linked"] is False
    with connect() as conn:
        row = conn.execute(
            """
            SELECT telegram_chat_id, telegram_username, telegram_display_name
            FROM subscribers WHERE email = %s
            """,
            ("tg-test-msg@example.com",),
        ).fetchone()
    assert row["telegram_chat_id"] is None
    assert row["telegram_username"] is None
    assert row["telegram_display_name"] is None
    denied = client.post("/api/telegram/unlink")
    assert denied.status_code == 401
