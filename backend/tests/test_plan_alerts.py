"""Klasyfikacja ogłoszeń planu, porównanie stref i alert raz na zdarzenie."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db, upsert_subscriber
from app.identity import hash_secret
from app.main import app
from app.plan_alerts import alert_message, dispatch_event_alerts
from app.plan_classify import classify_announcement, extract_deadline, mentions_plan
from app.plan_diff import diff_zones
from app.plan_fetch import PlanFetchError, set_http_get_impl
from app.plan_monitor import run_plan_monitor, set_scan_impl, set_zoning_impl
from app.plan_store import (
    get_snapshot,
    insert_event,
    save_snapshot_failure,
    save_snapshot_success,
    upsert_watch,
)
from app.trial import trial_window

WKT = "POLYGON((500000 400000,500010 400000,500010 400010,500000 400010,500000 400000))"


def test_classify_requires_plan_context_and_reads_deadline():
    assert classify_announcement("Gmina przystępuje do zakupu paliwa stałego") is None
    assert mentions_plan("przystąpienie do sporządzenia paliwa") is False

    start = classify_announcement(
        "Obwieszczenie o przystąpieniu do sporządzenia zmiany miejscowego planu zagospodarowania przestrzennego części wsi Józefosław"
    )
    assert start["plan_kind"] == "mpzp"
    assert start["event_type"] == "przystapienie"
    assert start["pending"] is True

    consult = classify_announcement(
        "Obwieszczenie o rozpoczęciu konsultacji społecznych dotyczących projektu planu ogólnego Gminy Grójec. Uwagi można składać do dnia 31 marca 2026 r."
    )
    assert consult["plan_kind"] == "pog"
    assert consult["event_type"] == "konsultacje"
    assert consult["deadline"] == "2026-03-31"

    display = classify_announcement(
        "Wyłożenie projektu MPZP do publicznego wglądu. Termin składania uwag: 20.11.2026"
    )
    assert display["event_type"] == "wylozenie"
    assert display["deadline"] == "2026-11-20"

    adopted = classify_announcement("Uchwała w sprawie uchwalenia planu ogólnego Gminy Grójec")
    assert adopted["event_type"] == "uchwalenie"
    assert adopted["pending"] is False

    studium = classify_announcement("Przystąpienie do sporządzenia zmiany studium uwarunkowań")
    assert studium["plan_kind"] == "studium"
    assert extract_deadline("bez daty") is None


def test_zone_diff_flags_sr_to_sj_and_farm_to_building():
    old = {
        "available": True,
        "dominant_symbol": "SR",
        "building_m2": 0,
        "agricultural_m2": 1200,
        "road_m2": 0,
        "pog_zones": [{"symbol": "SR", "code": "SR"}],
    }
    new = {
        "available": True,
        "dominant_symbol": "SJ",
        "building_m2": 1200,
        "agricultural_m2": 0,
        "road_m2": 0,
        "pog_zones": [{"symbol": "SJ", "code": "SJ"}],
    }
    changed = diff_zones(old, new)
    assert changed["przeznaczenie_changed"] is True
    assert changed["change_kind"] == "zmiana_przeznaczenia"
    assert "SR" in (changed["old_zone"] or "")
    assert "SJ" in (changed["new_zone"] or "")
    assert "Zmiana przeznaczenia" in changed["summary"]

    same = diff_zones(old, old)
    assert same["przeznaczenie_changed"] is False
    assert same["change_kind"] == "bez_zmiany"

    missing = diff_zones(old, {"available": False})
    assert missing["change_kind"] == "brak_danych"
    assert missing["przeznaczenie_changed"] is False


def _wipe_plan_rows():
    with connect() as conn:
        conn.execute("DELETE FROM plan_alert_deliveries")
        conn.execute("DELETE FROM plan_parcel_impacts")
        conn.execute("DELETE FROM plan_events")
        conn.execute("DELETE FROM plan_watches")
        conn.execute("DELETE FROM plan_source_snapshots")
        conn.execute("DELETE FROM subscribers WHERE email LIKE 'plan-alert-%'")
        conn.commit()


@pytest.fixture
def db_ready():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")
    _wipe_plan_rows()
    yield
    _wipe_plan_rows()
    set_http_get_impl(None)
    set_scan_impl(None)
    set_zoning_impl(None)


def _subscriber(email: str) -> dict:
    started, ends = trial_window()
    return upsert_subscriber(email, 30, None, None, hash_secret("token-" + email), started, ends)


def test_failed_fetch_does_not_overwrite_snapshot_with_empty(db_ready):
    save_snapshot_success("eziudp:140605", "abc", {"rows": 4, "pog": {"available": True}})
    save_snapshot_failure("eziudp:140605", "HTTP 503")
    saved = get_snapshot("eziudp:140605")
    assert saved["fingerprint"] == "abc"
    assert saved["payload"]["rows"] == 4
    assert saved["last_error"] == "HTTP 503"

    save_snapshot_failure("eziudp:141804", "timeout")
    assert get_snapshot("eziudp:141804") is None


def test_alert_is_sent_once_per_event_and_user(db_ready, monkeypatch):
    saved = _subscriber("plan-alert-once@example.com")
    upsert_watch(saved["id"], kind="gmina", gmina_teryt="140605", commune="Grójec", county="grójecki")
    event = insert_event(
        {
            "event_key": "test-once-1",
            "gmina_teryt": "140605",
            "commune": "Grójec",
            "county": "grójecki",
            "plan_kind": "pog",
            "event_type": "konsultacje",
            "title": "Konsultacje planu ogólnego",
            "source_url": "https://bip.grojecmiasto.pl/",
            "deadline": "2026-03-31",
            "baseline": False,
        }
    )
    sent = []
    monkeypatch.setattr("app.plan_alerts.telegram_configured", lambda: True)
    monkeypatch.setattr(
        "app.plan_alerts.deliver",
        lambda chat_id, text: sent.append(("tg", chat_id, text)) or 11,
    )
    monkeypatch.setattr(
        "app.plan_alerts.send_email",
        lambda **kwargs: sent.append(("email", kwargs["to"], kwargs["text"])) or {"sent": True},
    )
    with connect() as conn:
        conn.execute(
            "UPDATE subscribers SET telegram_chat_id = 4242 WHERE id = %s",
            (saved["id"],),
        )
        conn.commit()

    first = dispatch_event_alerts(event)
    second = dispatch_event_alerts(event)
    assert first == 1
    assert second == 0
    assert len([item for item in sent if item[0] == "email"]) == 1
    text = alert_message(event, [])
    assert "Grójec" in text
    assert "2026-03-31" in text
    assert "konsultacje" in text.lower() or "Konsultacje" in text


def test_baseline_event_does_not_alert(db_ready, monkeypatch):
    saved = _subscriber("plan-alert-base@example.com")
    upsert_watch(saved["id"], kind="gmina", gmina_teryt="141804", commune="Piaseczno", county="piaseczyński")
    event = insert_event(
        {
            "event_key": "test-baseline-1",
            "gmina_teryt": "141804",
            "commune": "Piaseczno",
            "county": "piaseczyński",
            "plan_kind": "mpzp",
            "event_type": "dataset_new",
            "title": "Pierwszy odczyt",
            "baseline": True,
        }
    )
    monkeypatch.setattr("app.plan_alerts.send_email", lambda **kwargs: {"sent": True})
    assert dispatch_event_alerts(event) == 0


def test_watch_api_requires_subscription_and_lists_events(db_ready):
    client = TestClient(app)
    denied = client.post("/api/plan-watches", json={"kind": "gmina", "gmina_teryt": "140605"})
    assert denied.status_code == 401

    started, ends = trial_window()
    saved = upsert_subscriber(
        "plan-alert-api@example.com",
        30,
        None,
        None,
        hash_secret("api-token"),
        started,
        ends,
    )
    created = client.post(
        "/api/plan-watches",
        json={"kind": "gmina", "gmina_teryt": "140605", "commune": "Grójec"},
        headers={"Authorization": "Bearer api-token"},
    )
    assert created.status_code == 200
    listed = client.get("/api/plan-watches", headers={"Authorization": "Bearer api-token"})
    assert listed.status_code == 200
    assert listed.json()["items"]
    events = client.get("/api/plan-events?gmina=140605")
    assert events.status_code == 200
    assert "items" in events.json()
    gminy = client.get("/api/plan-gminy")
    assert gminy.status_code == 200
    names = {item["name"] for item in gminy.json()["items"]}
    assert "Grójec" in names
    assert "Piaseczno" in names
    _ = saved


def test_monitor_records_zone_change_for_watched_parcel(db_ready):
    saved = _subscriber("plan-alert-diff@example.com")
    upsert_watch(
        saved["id"],
        kind="parcel",
        gmina_teryt="140605",
        teryt="140605_5.0041.26",
        commune="Grójec",
        county="grójecki",
    )
    from app.db import upsert_parcel

    upsert_parcel(
        {
            "teryt": "140605_5.0041.26",
            "voivodeship": "mazowieckie",
            "county": "grójecki",
            "commune": "Grójec",
            "precinct": "Zakrzewska Wola",
            "parcel_number": "26",
            "area_m2": 100,
            "has_mpzp": True,
            "has_protected_soil": False,
            "direct_public_road_access": True,
            "neighbors_100m": 1,
            "rcn_median_per_m2": 20,
        },
        {
            "zoning": {
                "available": True,
                "dominant_symbol": "SR",
                "building_m2": 0,
                "agricultural_m2": 100,
                "road_m2": 0,
            }
        },
        WKT,
    )

    def fake_scan(gmina):
        event = insert_event(
            {
                "event_key": "scan-diff-1",
                "gmina_teryt": gmina["teryt"],
                "commune": gmina.get("name"),
                "county": gmina.get("county"),
                "plan_kind": "pog",
                "event_type": "dataset_changed",
                "title": "Zmiana POG",
                "baseline": False,
            }
        )
        return {"events": [event] if event else [], "errors": []}

    def fake_zoning(teryt, geom):
        return {
            "available": True,
            "dominant_symbol": "SJ",
            "building_m2": 100,
            "agricultural_m2": 0,
            "road_m2": 0,
        }

    set_scan_impl(fake_scan)
    set_zoning_impl(fake_zoning)
    result = run_plan_monitor(gminy=[{"teryt": "140605", "name": "Grójec", "county": "grójecki", "bbox": None}])
    assert result["ok"] is True
    with connect() as conn:
        row = conn.execute(
            "SELECT change_kind, old_zone, new_zone FROM plan_parcel_impacts WHERE teryt = %s",
            ("140605_5.0041.26",),
        ).fetchone()
        conn.execute("DELETE FROM parcels WHERE teryt = %s", ("140605_5.0041.26",))
        conn.commit()
    assert row["change_kind"] == "zmiana_przeznaczenia"
    assert "SR" in (row["old_zone"] or "")
    assert "SJ" in (row["new_zone"] or "")


def test_fetch_error_is_not_treated_as_empty_feed():
    def boom(url):
        raise PlanFetchError("niedostępne")

    set_http_get_impl(boom)
    from app.plan_fetch import fetch_text

    with pytest.raises(PlanFetchError):
        fetch_text("https://example.test/bip")
    set_http_get_impl(None)


def test_expired_plan_cannot_watch(db_ready):
    client = TestClient(app)
    past = datetime.now(timezone.utc) - timedelta(days=10)
    upsert_subscriber(
        "plan-alert-expired@example.com",
        30,
        None,
        None,
        hash_secret("expired-token"),
        past,
        past + timedelta(days=1),
    )
    response = client.post(
        "/api/plan-watches",
        json={"kind": "gmina", "gmina_teryt": "140605"},
        headers={"Authorization": "Bearer expired-token"},
    )
    assert response.status_code == 403
