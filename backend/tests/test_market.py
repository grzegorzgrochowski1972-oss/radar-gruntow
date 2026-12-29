from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import (
    connect,
    init_db,
    save_market_watch,
    upsert_market_listing,
    upsert_parcel,
    upsert_subscriber,
)
from app.identity import hash_secret
from app.listings import SANITY_NOTE, compare_listing_to_rcn
from app.market import apply_user_threshold, evaluate_market_item, listing_matches_watch, scan_market
from app.market_notify import notify_new_market_listings
from app.market_scan import dedupe_key, parse_html_cards, parse_open_json, parse_rss_feed, reset_scan_state
from app.market_sources import SOURCES, enabled_sources, source_by_id
from app.main import app
from app.trial import trial_window

FIXTURES = Path(__file__).parent / "fixtures" / "market"
WKT = "POLYGON((500000 400000,500010 400000,500010 400010,500000 400010,500000 400000))"
SOURCE_JSON = source_by_id("tu-zamieszkam-dane")
SOURCE_RSS = source_by_id("tu-zamieszkam-rss")
SOURCE_HTML = {
    "id": "fixture-html",
    "name": "Fixture HTML",
    "url": "https://portal.example/dzialki",
    "enabled": True,
}


def test_enabled_sources_are_only_open_feeds():
    enabled = {item["id"] for item in enabled_sources()}
    assert enabled == {"tu-zamieszkam-dane", "tu-zamieszkam-rss"}
    for source_id in ("olx", "otodom", "gratka", "morizon", "adresowo", "nieruchomosci-online"):
        source = source_by_id(source_id)
        assert source is not None
        assert source["enabled"] is False
        assert source["reason"]
    assert all(item.get("reason") for item in SOURCES)


def test_open_json_keeps_land_and_skips_flats_finished_and_demo():
    payload = (FIXTURES / "tuzamieszkam_dane.json").read_text(encoding="utf-8")
    items = parse_open_json(payload, source=SOURCE_JSON)
    titles = [item["title"] for item in items]
    assert len(items) == 2
    assert any("Kosowie" in title for title in titles)
    assert any("Piasecznie" in title for title in titles)
    kowala = next(item for item in items if item["gmina"] == "Kowala")
    assert kowala["price_pln"] == 92000
    assert kowala["area_m2"] == 761
    assert kowala["price_per_m2"] == round(92000 / 761, 2)
    assert kowala["source_url"].startswith("https://kowala.biuletyn.net/")
    assert kowala["listed_at"] == "2026-12-22"
    assert "zdję" not in (kowala.get("title") or "").lower()


def test_rss_feed_parses_polish_price_and_area_and_skips_flat():
    payload = (FIXTURES / "tuzamieszkam_feed.xml").read_text(encoding="utf-8")
    items = parse_rss_feed(payload, source=SOURCE_RSS)
    assert len(items) == 2
    kowala = next(item for item in items if "Kosowie" in (item["title"] or ""))
    assert kowala["price_pln"] == 92000
    assert kowala["area_m2"] == 761
    assert kowala["gmina"] == "Kowala"
    assert kowala["wojewodztwo"] == "mazowieckie"
    assert kowala["location_text"] == "Kowala, mazowieckie"
    assert "utm_" not in kowala["source_url"]
    grojec = next(item for item in items if "Grójcu" in (item["title"] or "") or "Grójec" in (item["title"] or ""))
    assert grojec["area_m2"] == 1200
    assert grojec["price_pln"] is None


def test_html_fixture_extracts_key_fields_without_full_description():
    payload = (FIXTURES / "listing_cards.html").read_text(encoding="utf-8")
    items = parse_html_cards(payload, source=SOURCE_HTML, page_url="https://portal.example/dzialki")
    assert len(items) == 2
    grojec = items[0]
    assert grojec["price_pln"] == 120000
    assert grojec["area_m2"] == 1500
    assert grojec["gmina"] == "Grójec"
    assert grojec["source_url"].endswith("dzialka-grojec-1")
    piaseczno = items[1]
    assert piaseczno["price_pln"] == 210000
    assert piaseczno["area_m2"] == 1500
    assert piaseczno["listed_at"] == "2026-12-21"


def test_dedupe_key_matches_same_plot_from_two_sources():
    left = {
        "title": "Działka budowlana 761 m² (dz. 1080/101) w Kosowie — gm. Kowala",
        "gmina": "Kowala",
        "price_pln": 92000,
        "area_m2": 761,
        "teryt": None,
    }
    right = dict(left)
    right["gmina"] = "Kowala-Kolonia"
    assert dedupe_key(left) == dedupe_key({**left, "price_pln": 92040, "area_m2": 764})
    assert dedupe_key(left) == dedupe_key(right)
    assert dedupe_key(left) != dedupe_key({**left, "price_pln": 150000})


def test_implausible_rate_skips_rcn_comparison():
    result = compare_listing_to_rcn(
        {"price_pln": 50, "area_m2": 1000, "price_per_m2": 0.05, "gmina": "Grójec"},
        location_rows=[{"rcn_median_per_m2": 80}],
    )
    assert result["comparable"] is False
    assert result["discount_pct"] is None
    assert result["rcn_note"] == SANITY_NOTE
    assert result["sanity_ok"] is False


def test_threshold_uses_subscriber_discount():
    item = {"discount_pct": 25, "comparable": True}
    assert apply_user_threshold(item, 30)["is_opportunity"] is False
    assert apply_user_threshold(item, 20)["is_opportunity"] is True


def test_watch_defaults_to_subscriber_area_and_price_filters():
    item = {"gmina": "Grójec", "location_text": "Grójec, mazowieckie", "price_pln": 120000, "area_m2": 1500, "title": "Działka"}
    subscriber = {"area_label": "powiat grójecki"}
    assert listing_matches_watch(item, {"areas": []}, subscriber) is True
    assert listing_matches_watch(item, {"areas": ["Piaseczno"]}, subscriber) is False
    assert listing_matches_watch(item, {"areas": ["Grójec"], "max_price_pln": 100000}, subscriber) is False
    assert listing_matches_watch(item, {"areas": ["Grójec"], "min_area_m2": 1000}, subscriber) is True
    other = {"gmina": "Jabłonna", "location_text": "Jabłonna, mazowieckie", "title": "Działka w Chotomowie", "price_pln": 120000, "area_m2": 1500}
    assert listing_matches_watch(other, {"areas": ["Piaseczno", "Grójec"]}, subscriber) is False


def _db_or_skip():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")


def _wipe_market_rows():
    with connect() as conn:
        conn.execute("DELETE FROM market_listing_alerts")
        conn.execute("DELETE FROM market_listings")
        conn.execute("DELETE FROM market_fetch_cache")
        conn.execute("DELETE FROM market_watch WHERE subscriber_id IN (SELECT id FROM subscribers WHERE email IN ('rynek@example.com', 'stary@example.com'))")
        conn.commit()


def test_scan_dedupes_json_and_rss_and_alerts_once(monkeypatch):
    _db_or_skip()
    _wipe_market_rows()
    reset_scan_state()
    json_body = (FIXTURES / "tuzamieszkam_dane.json").read_text(encoding="utf-8")
    rss_body = (FIXTURES / "tuzamieszkam_feed.xml").read_text(encoding="utf-8")

    def fake_get(url: str) -> str:
        if url.endswith("dane.json"):
            return json_body
        if url.endswith("feed.xml"):
            return rss_body
        raise RuntimeError(f"nieoczekiwany URL {url}")

    monkeypatch.setattr("app.market_scan._http_get_impl", fake_get)
    monkeypatch.setattr("app.market_scan.CACHE_TTL", __import__("datetime").timedelta(seconds=0))

    upsert_parcel(
        {
            "teryt": "140605_5.0041.26",
            "voivodeship": "mazowieckie",
            "county": "radomski",
            "commune": "Kowala",
            "precinct": "Kosów",
            "parcel_number": "1080/101",
            "area_m2": 761,
            "has_mpzp": False,
            "has_protected_soil": False,
            "direct_public_road_access": True,
            "neighbors_100m": 2,
            "rcn_median_per_m2": 200,
        },
        {
            "teryt": "140605_5.0041.26",
            "valuation": {"ready": True, "median_per_m2": 200, "n": 5, "area_m2_used": 761},
        },
        WKT,
    )

    started, ends = trial_window()
    token_hash = hash_secret("market-token")
    saved = upsert_subscriber("rynek@example.com", 30, "Kowala", None, token_hash, started, ends)
    save_market_watch(
        saved["id"],
        {"auto_alerts": True, "areas": ["Kowala"], "min_price_pln": None, "max_price_pln": None, "min_area_m2": None, "max_area_m2": None},
    )

    sent = {"telegram": 0, "email": 0}

    def fake_deliver(chat_id, text):
        sent["telegram"] += 1
        assert "Nowe ogłoszenie z rynku" in text
        assert "92 000 zł" in text or "92000" in text
        return 11

    def fake_email(to, item):
        sent["email"] += 1
        assert to == "rynek@example.com"
        assert item["discount_pct"] is not None
        return {"ok": True, "sent": True}

    monkeypatch.setattr("app.market_notify.deliver", fake_deliver)
    monkeypatch.setattr("app.market_notify.send_market_listing_email", fake_email)
    monkeypatch.setattr("app.market_notify.telegram_configured", lambda: True)

    with connect() as conn:
        conn.execute("UPDATE subscribers SET telegram_chat_id = 12345 WHERE id = %s", (saved["id"],))
        conn.commit()

    first = scan_market()
    assert first["fetched"] >= 3
    second = scan_market()
    assert sent["email"] == 1
    assert sent["telegram"] == 1
    assert second["new_canonical"] == 0

    client = TestClient(app)
    denied = client.get("/api/market/listings")
    assert denied.status_code == 401
    listed = client.get("/api/market/listings?watch_only=true", headers={"Authorization": "Bearer market-token"})
    assert listed.status_code == 200
    body = listed.json()
    titles = [item["title"] for item in body["items"]]
    assert any("Kosowie" in (title or "") for title in titles)
    kowala_rows = [item for item in body["items"] if item.get("gmina") == "Kowala"]
    assert len(kowala_rows) == 1
    assert kowala_rows[0]["is_opportunity"] is True

    watch = client.put(
        "/api/market/watch",
        headers={"Authorization": "Bearer market-token"},
        json={"auto_alerts": False, "areas": ["Kowala"]},
    )
    assert watch.status_code == 200
    assert watch.json()["watch"]["auto_alerts"] is False


def test_expired_plan_cannot_read_market_listings():
    _db_or_skip()
    _wipe_market_rows()
    started = datetime.now(timezone.utc) - timedelta(days=10)
    ends = datetime.now(timezone.utc) - timedelta(days=3)
    token_hash = hash_secret("expired-market")
    upsert_subscriber("stary@example.com", 30, "Grójec", None, token_hash, started, ends)
    client = TestClient(app)
    response = client.get("/api/market/listings", headers={"Authorization": "Bearer expired-market"})
    assert response.status_code == 403


def test_evaluate_market_item_uses_saved_rcn_median():
    _db_or_skip()
    _wipe_market_rows()
    upsert_parcel(
        {
            "teryt": "140605_5.0041.99",
            "voivodeship": "mazowieckie",
            "county": "grójecki",
            "commune": "Grójec",
            "precinct": "Grójec",
            "parcel_number": "99",
            "area_m2": 1500,
            "has_mpzp": False,
            "has_protected_soil": False,
            "direct_public_road_access": True,
            "neighbors_100m": 2,
            "rcn_median_per_m2": 100,
        },
        {"valuation": {"ready": True, "median_per_m2": 100, "n": 4, "area_m2_used": 1500}},
        WKT,
    )
    evaluated = evaluate_market_item(
        {
            "title": "Działka w Grójcu",
            "price_pln": 60000,
            "area_m2": 1500,
            "price_per_m2": 40,
            "gmina": "Grójec",
            "teryt": "140605_5.0041.99",
            "location_text": "Grójec",
        }
    )
    assert evaluated["comparable"] is True
    assert evaluated["discount_pct"] == 60
    assert evaluated["is_opportunity"] is True
