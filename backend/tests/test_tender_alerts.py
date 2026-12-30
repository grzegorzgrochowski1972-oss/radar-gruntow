from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db, save_market_watch, upsert_subscriber
from app.identity import hash_secret
from app.main import app
from app.market import listing_matches_watch
from app.tender_notify import (
    notify_tender_opportunities,
    tender_alert_key,
    tender_as_listing,
    tender_needs_check,
    tender_telegram_message,
)
from app.tenders import refresh_tenders, reset_tender_cache
from app.trial import trial_window

EMAIL = "przetarg-alert@example.com"
OTHER = "przetarg-obcy@example.com"


@pytest.fixture(autouse=True)
def _cleanup_tender_alert_subscribers():
    yield
    try:
        init_db()
        _wipe()
    except Exception:
        pass


def _db_or_skip():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")


def _silence_other_subscribers(keep_id: int) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO market_watch (subscriber_id, auto_alerts, tender_alerts, areas)
            SELECT id, FALSE, FALSE, '[]'::jsonb
            FROM subscribers
            WHERE id <> %s
            ON CONFLICT (subscriber_id) DO UPDATE SET
                auto_alerts = FALSE,
                tender_alerts = FALSE,
                updated_at = NOW()
            """,
            (keep_id,),
        )
        conn.commit()


def _wipe():
    with connect() as conn:
        conn.execute(
            """
            DELETE FROM tender_alert_deliveries
            WHERE subscriber_id IN (SELECT id FROM subscribers WHERE email IN (%s, %s))
            """,
            (EMAIL, OTHER),
        )
        conn.execute(
            "DELETE FROM market_watch WHERE subscriber_id IN (SELECT id FROM subscribers WHERE email IN (%s, %s))",
            (EMAIL, OTHER),
        )
        conn.execute(
            """
            UPDATE subscribers
            SET telegram_chat_id = NULL,
                telegram_linked_at = NULL,
                telegram_username = NULL,
                telegram_display_name = NULL,
                telegram_profile_fetched_at = NULL,
                telegram_test_sent_at = NULL
            WHERE email IN (%s, %s)
            """,
            (EMAIL, OTHER),
        )
        conn.commit()


def _subscriber(*, threshold=30, area="Grójec", email=EMAIL, token="tender-alert-token"):
    started, ends = trial_window()
    saved = upsert_subscriber(email, threshold, area, None, hash_secret(token), started, ends)
    with connect() as conn:
        conn.execute("UPDATE subscribers SET telegram_chat_id = 4242 WHERE id = %s", (saved["id"],))
        conn.commit()
    saved["telegram_chat_id"] = 4242
    return saved


def _item(**overrides):
    item = {
        "title": "Sprzedaż działki w Grójcu",
        "url": "https://bip.example.pl/okazja-alert",
        "price_total": 70000,
        "area_m2": 1000,
        "price_per_m2": 70,
        "teryt": "140605_5.0041.26",
        "deadline": "2027-03-01",
        "gmina": "Grójec",
        "powiat": "grójecki",
        "county": "grójecki",
        "obreb": "Zakrzewska Wola",
        "parcel_numbers": ["26"],
        "rcn_median_per_m2": 100,
        "rcn_transactions": 8,
        "discount_pct": 30,
        "rcn_note": "mediana RCN działek niezabudowanych w gminie Grójec (8 transakcji)",
        "in_target_area": True,
    }
    item.update(overrides)
    return item


def test_tender_area_match_reuses_market_watch_rules():
    item = tender_as_listing(_item())
    subscriber = {"area_label": "powiat grójecki"}
    assert listing_matches_watch(item, {"areas": []}, subscriber) is True
    assert listing_matches_watch(item, {"areas": ["Grójec"]}, subscriber) is True
    assert listing_matches_watch(item, {"areas": ["powiat piaseczyński"]}, subscriber) is False
    assert listing_matches_watch(item, {"areas": ["Grójec"], "max_price_pln": 50000}, subscriber) is False
    assert listing_matches_watch(item, {"areas": ["Grójec"], "min_area_m2": 800}, subscriber) is True
    assert listing_matches_watch(tender_as_listing(_item(gmina="Piaseczno", powiat="piaseczyński", title="Działka w Piasecznie")), {"areas": ["Grójec"]}, subscriber) is False


def test_sanity_guard_marks_tender_for_skip():
    assert tender_needs_check(_item()) is False
    assert tender_needs_check(_item(rcn_note="Cena lub powierzchnia wymaga sprawdzenia w ogłoszeniu")) is True
    assert tender_alert_key(_item()) == tender_alert_key(_item())
    assert "140605_5.0041.26" in tender_alert_key(_item())


def test_telegram_message_contains_required_fields():
    text = tender_telegram_message(_item())
    assert "Sprzedaż działki w Grójcu" in text
    assert "Grójec" in text
    assert "Zakrzewska Wola" in text
    assert "70 000 zł" in text or "70000" in text
    assert "1 000 m²" in text or "1000" in text
    assert "70" in text
    assert "100" in text
    assert "8" in text
    assert "30" in text
    assert "2027-03-01" in text
    assert "https://bip.example.pl/okazja-alert" in text
    assert "radargruntow.pl/?teryt=" in text
    assert "140605_5.0041.26" in text


def test_notify_respects_threshold_area_guard_and_dedupe(monkeypatch):
    _db_or_skip()
    _wipe()
    saved = _subscriber(threshold=30, area="Grójec")
    save_market_watch(
        saved["id"],
        {
            "auto_alerts": True,
            "tender_alerts": True,
            "areas": ["Grójec"],
            "min_price_pln": None,
            "max_price_pln": None,
            "min_area_m2": None,
            "max_area_m2": None,
        },
    )
    _silence_other_subscribers(saved["id"])
    sent = {"telegram": 0, "email": 0, "texts": []}

    def fake_deliver(chat_id, text):
        sent["telegram"] += 1
        sent["texts"].append(text)
        assert chat_id == 4242
        return 21

    def fake_email(to, item):
        sent["email"] += 1
        assert to == EMAIL
        assert item["discount_pct"] == 30
        return {"ok": True, "sent": True}

    monkeypatch.setattr("app.tender_notify.deliver", fake_deliver)
    monkeypatch.setattr("app.tender_notify.send_tender_opportunity_email", fake_email)
    monkeypatch.setattr("app.tender_notify.telegram_configured", lambda: True)

    below = _item(url="https://bip.example.pl/za-malo", discount_pct=20, price_total=80000, price_per_m2=80)
    other_area = _item(
        url="https://bip.example.pl/piaseczno",
        title="Sprzedaż działki w Piasecznie",
        gmina="Piaseczno",
        powiat="piaseczyński",
        county="piaseczyński",
        teryt="141804_5.0012.1",
        obreb="Piaseczno",
    )
    guarded = _item(
        url="https://bip.example.pl/straznik",
        discount_pct=None,
        rcn_note="Cena lub powierzchnia wymaga sprawdzenia w ogłoszeniu",
        price_per_m2=None,
    )
    match = _item()

    first = notify_tender_opportunities([below, other_area, guarded, match])
    assert first == 1
    assert sent["telegram"] == 1
    assert sent["email"] == 1
    assert "Sprzedaż działki w Grójcu" in sent["texts"][0]

    second = notify_tender_opportunities([below, other_area, guarded, match])
    assert second == 0
    assert sent["telegram"] == 1
    assert sent["email"] == 1

    with connect() as conn:
        rows = conn.execute(
            "SELECT tender_key, telegram_sent_at, email_sent_at FROM tender_alert_deliveries WHERE subscriber_id = %s",
            (saved["id"],),
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["telegram_sent_at"] is not None
    assert rows[0]["email_sent_at"] is not None


def test_notify_uses_subscriber_threshold_and_skips_disabled_toggle(monkeypatch):
    _db_or_skip()
    _wipe()
    saved = _subscriber(threshold=20, area="Grójec")
    save_market_watch(
        saved["id"],
        {
            "auto_alerts": True,
            "tender_alerts": True,
            "areas": ["Grójec"],
            "min_price_pln": None,
            "max_price_pln": None,
            "min_area_m2": None,
            "max_area_m2": None,
        },
    )
    _silence_other_subscribers(saved["id"])
    sent = {"n": 0}

    def fake_deliver(chat_id, text):
        sent["n"] += 1
        return 3

    monkeypatch.setattr("app.tender_notify.deliver", fake_deliver)
    monkeypatch.setattr("app.tender_notify.send_tender_opportunity_email", lambda to, item: {"ok": True, "sent": True})
    monkeypatch.setattr("app.tender_notify.telegram_configured", lambda: True)

    mild = _item(url="https://bip.example.pl/rabat-25", discount_pct=25, price_total=75000, price_per_m2=75)
    assert notify_tender_opportunities([mild]) == 1
    assert sent["n"] == 1

    save_market_watch(
        saved["id"],
        {
            "auto_alerts": True,
            "tender_alerts": False,
            "areas": ["Grójec"],
            "min_price_pln": None,
            "max_price_pln": None,
            "min_area_m2": None,
            "max_area_m2": None,
        },
    )
    again = _item(url="https://bip.example.pl/kolejna", discount_pct=40, price_total=60000, price_per_m2=60)
    assert notify_tender_opportunities([again]) == 0
    assert sent["n"] == 1


def test_expired_plan_does_not_get_tender_alert(monkeypatch):
    _db_or_skip()
    _wipe()
    started = datetime.now(timezone.utc) - timedelta(days=10)
    ends = datetime.now(timezone.utc) - timedelta(days=3)
    saved = upsert_subscriber(OTHER, 30, "Grójec", None, hash_secret("expired-tender"), started, ends)
    with connect() as conn:
        conn.execute(
            "UPDATE subscribers SET trial_started_at = %s, trial_ends_at = %s, plan_code = 'trial' WHERE id = %s",
            (started, ends, saved["id"]),
        )
        conn.execute(
            """
            UPDATE market_watch
            SET auto_alerts = FALSE, tender_alerts = FALSE
            WHERE subscriber_id IN (SELECT id FROM subscribers WHERE email = %s)
            """,
            (EMAIL,),
        )
        conn.commit()
    save_market_watch(
        saved["id"],
        {"auto_alerts": True, "tender_alerts": True, "areas": ["Grójec"]},
    )
    _silence_other_subscribers(saved["id"])
    monkeypatch.setattr("app.tender_notify.telegram_configured", lambda: True)
    monkeypatch.setattr("app.tender_notify.deliver", lambda chat_id, text: 1)
    monkeypatch.setattr("app.tender_notify.send_tender_opportunity_email", lambda to, item: {"ok": True, "sent": True})
    notify_tender_opportunities([_item()])
    with connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM tender_alert_deliveries WHERE subscriber_id = %s",
            (saved["id"],),
        ).fetchone()["n"]
    assert count == 0


def test_refresh_sends_existing_opportunities_once(monkeypatch):
    _db_or_skip()
    _wipe()
    saved = _subscriber(threshold=30, area="Grójec", token="tender-refresh-token")
    save_market_watch(
        saved["id"],
        {"auto_alerts": True, "tender_alerts": True, "areas": ["Grójec"]},
    )
    _silence_other_subscribers(saved["id"])

    class Known:
        id = "known-alert-refresh"
        name = "BIP test"
        url = "https://bip.example.pl/lista"

        def fetch(self):
            return [
                {
                    "title": "Sprzedaż działki w Grójcu",
                    "url": "https://bip.example.pl/okazja-refresh",
                    "source_name": self.name,
                    "price_total": 70000,
                    "area_m2": 1000,
                    "teryt": "140605_5.0041.26",
                    "deadline": "2027-03-01",
                    "county": "grójecki",
                    "gmina": "Grójec",
                    "obreb": "Zakrzewska Wola",
                }
            ]

    monkeypatch.setattr("app.tenders.PROVIDERS", [Known()])
    monkeypatch.setattr(
        "app.tenders._rcn_lookup_impl",
        lambda item: {
            "ready": True,
            "median_per_m2": 100,
            "transactions": 8,
            "label": "mediana RCN działek niezabudowanych w gminie Grójec (8 transakcji)",
        },
    )
    monkeypatch.setattr("app.tender_notify.deliver", lambda chat_id, text: 9)
    monkeypatch.setattr("app.tender_notify.send_tender_opportunity_email", lambda to, item: {"ok": True, "sent": True})
    monkeypatch.setattr("app.tender_notify.telegram_configured", lambda: True)

    reset_tender_cache()
    first = refresh_tenders()
    assert first["items"]
    assert first["items"][0]["discount_pct"] == 30
    reset_tender_cache()
    second = refresh_tenders()
    assert second["items"][0]["url"] == "https://bip.example.pl/okazja-refresh"

    with connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM tender_alert_deliveries WHERE subscriber_id = %s",
            (saved["id"],),
        ).fetchone()["n"]
    assert count == 1
    reset_tender_cache()


def test_watch_api_persists_tender_alerts_toggle():
    _db_or_skip()
    _wipe()
    started, ends = trial_window()
    token = "tender-watch-token"
    saved = upsert_subscriber(EMAIL, 30, "Grójec", None, hash_secret(token), started, ends)
    client = TestClient(app)
    stored = client.put(
        "/api/market/watch",
        headers={"Authorization": f"Bearer {token}"},
        json={"auto_alerts": True, "tender_alerts": False, "areas": ["Grójec"]},
    )
    assert stored.status_code == 200
    assert stored.json()["watch"]["tender_alerts"] is False
    loaded = client.get("/api/market/watch", headers={"Authorization": f"Bearer {token}"})
    assert loaded.status_code == 200
    assert loaded.json()["watch"]["tender_alerts"] is False
    assert saved["id"]
