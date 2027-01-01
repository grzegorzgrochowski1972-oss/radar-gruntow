from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db, upsert_parcel
from app.identity import hash_secret
from app.main import app
from app.telegram import TelegramError, handle_update

WKT = "POLYGON((500000 400000,500010 400000,500010 400010,500000 400010,500000 400000))"


def test_analyze_requires_a_query_or_a_click():
    client = TestClient(app)
    response = client.post("/api/analyze", json={})
    assert response.status_code == 400


def test_homepage_uses_ar_brand_and_svg_logo():
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    assert "<title>Radar Gruntów: analiza działek, MPZP i RCN</title>" in html
    assert 'rel="icon"' in html
    assert 'type="image/svg+xml"' in html
    assert 'href="/static/ar-logo.svg?v=' in html
    assert 'src="/static/ar-logo.svg?v=' in html
    assert ">RG<" not in html
    assert "<h1>Radar Gruntów</h1>" in html
    assert "Analiza działek z mapą, planami i cenami" in html
    assert "Ar — Radar gruntów" not in html
    logo = client.get("/static/ar-logo.svg")
    assert logo.status_code == 200
    assert "svg" in logo.headers.get("content-type", "")
    assert "#0D5C5C" in logo.text
    assert "M17 37.5A9.5 9.5 0 0 1 26.5 47" in logo.text
    assert "#2EE6B8" not in logo.text


def test_homepage_search_hint_sits_under_search_not_over_map():
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    assert 'id="empty"' in html
    assert "Wpisz działkę albo kliknij mapę" in html
    assert 'id="empty-dismiss"' in html
    assert 'aria-label="Zamknij wskazówkę"' in html
    assert 'class="search-cluster"' in html
    empty_at = html.find('id="empty"')
    search_at = html.find('id="search-form"')
    stage_at = html.find('class="stage"')
    map_at = html.find('id="map"')
    assert 0 <= search_at < empty_at < stage_at < map_at
    assert "Wpisz działkę albo kliknij mapę" not in html[stage_at:]
    css = client.get("/static/app.css")
    assert css.status_code == 200
    assert "left: 50%" not in css.text.split(".empty {", 1)[1].split("}", 1)[0]
    js = client.get("/static/app.js")
    assert js.status_code == 200
    assert "radar-gruntow-search-hint-dismissed" in js.text
    assert "localStorage.setItem(SEARCH_HINT_KEY" in js.text


def test_mobile_parcel_sheet_collapses_without_changing_desktop_card():
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    assert 'id="card"' in html
    css = client.get("/static/app.css")
    assert css.status_code == 200
    css_text = css.text
    desktop_card = css_text.split(".card {", 1)[1].split("}", 1)[0]
    assert "right: 16px" in desktop_card
    assert "width: min(420px, calc(100% - 32px))" in desktop_card
    mobile = css_text.split("@media (max-width: 768px)", 1)[1]
    assert ".card.is-sheet.is-collapsed" in mobile
    assert ".parcel-sheet-handle" in mobile
    assert "overflow-x: hidden" in mobile
    js = client.get("/static/app.js")
    assert js.status_code == 200
    js_text = js.text
    assert "Zwiń panel działki" in js_text
    assert "Rozwiń panel działki" in js_text
    assert 'aria-expanded' in js_text
    assert 'aria-controls", "parcel-sheet-body"' in js_text
    assert "radar-gruntow-parcel-sheet" in js_text
    assert "sessionStorage.setItem(PARCEL_SHEET_KEY" in js_text
    assert "map.resize()" in js_text
    assert "Zamknij panel działki" in js_text


def test_desktop_layout_keeps_mobile_tabs_and_adds_light_chrome():
    client = TestClient(app)
    html = client.get("/").text
    css = client.get("/static/app.css").text
    js = client.get("/static/app.js").text
    assert 'id="desktop-menu-open"' in html
    assert 'id="side-collapse"' in html
    assert 'id="side-tab-dzialki"' in html
    assert 'id="side-tab-konto"' in html
    assert "Konto i alerty" in html
    assert 'data-mobile-tab="mapa"' in html
    assert 'data-mobile-tab="dzialki"' in html
    assert 'data-mobile-tab="menu"' in html
    assert "@media (min-width: 769px)" in css
    assert "--sidebar-w: 340px" in css
    assert "radar-gruntow-desktop-sidebar" in js
    assert "localStorage.setItem(DESKTOP_SIDEBAR_KEY" in js
    assert "Pokaż warstwy mapy" in js
    mobile = css.split("@media (max-width: 768px)", 1)[1].split("@media (min-width: 769px)", 1)[0]
    assert ".mobile-tabs" in mobile
    assert "body.mobile-tab-mapa .side { display: none; }" in mobile
    assert ".card.is-sheet.is-collapsed" in mobile


def _walk_geojson_coords(node, acc):
    if not node:
        return
    if isinstance(node[0], (int, float)):
        acc.append(node)
        return
    for child in node:
        _walk_geojson_coords(child, acc)


def test_analyze_returns_wgs84_zone_geojson_for_four_categories(monkeypatch):
    from shapely.geometry import box

    from app.zoning import serializable_zoning, split_parcel_by_zones

    parcel = box(631520, 449760, 631560, 450060)
    zoning = split_parcel_by_zones(
        parcel,
        [
            {
                "geom": box(631520, 449925, 631560, 450060),
                "code": "163SJ",
                "symbol": "SJ",
                "description": "strefa budowlana",
                "class": "building",
            },
            {
                "geom": box(631520, 449760, 631560, 449915),
                "code": "60SR",
                "symbol": "SR",
                "description": "strefa rolna",
                "class": "agricultural",
            },
            {
                "geom": box(631520, 449915, 631560, 449925),
                "code": "61SI",
                "symbol": "SI",
                "description": "droga",
                "class": "road",
            },
        ],
        [],
        [
            {
                "geom": box(631520, 449960, 631560, 450020),
                "code": "278OUZ",
                "symbol": "OUZ",
                "description": "obszar uzupełnienia zabudowy",
                "class": None,
            }
        ],
    )
    public = serializable_zoning(zoning)

    def fake_lookup(query=None, lon=None, lat=None):
        return {
            "teryt": "140605_5.0041.26",
            "zoning": public,
            "zone_geojson": public["zone_geojson"],
            "wkt": "POLYGON((631520 449760,631560 449760,631560 450060,631520 450060,631520 449760))",
            "geojson": {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": []}, "properties": {}},
        }

    monkeypatch.setattr("app.main.lookup", fake_lookup)
    monkeypatch.setattr("app.main.upsert_parcel", lambda *args, **kwargs: None)
    client = TestClient(app)
    response = client.post("/api/analyze", json={"query": "140605_5.0041.26"})
    assert response.status_code == 200
    body = response.json()
    geojson = body["zone_geojson"]
    assert geojson["type"] == "FeatureCollection"
    classes = {feature["properties"]["class"] for feature in geojson["features"]}
    assert classes == {"building", "non_building", "road", "ouz"}
    assert body["zoning"]["zone_geojson"]["features"]
    for feature in geojson["features"]:
        coords = []
        _walk_geojson_coords(feature["geometry"]["coordinates"], coords)
        assert coords
        for lon, lat in coords:
            assert 14 <= lon <= 25
            assert 48 <= lat <= 56


def test_analyze_returns_empty_zone_geojson_when_wfs_missing(monkeypatch):
    from app.zoning import serializable_zoning, unavailable_zoning

    public = serializable_zoning(unavailable_zoning("Gminny WFS planu nie odpowiedział."))

    def fake_lookup(query=None, lon=None, lat=None):
        return {
            "teryt": "140605_5.0041.99",
            "zoning": public,
            "zone_geojson": public["zone_geojson"],
            "wkt": WKT,
        }

    monkeypatch.setattr("app.main.lookup", fake_lookup)
    monkeypatch.setattr("app.main.upsert_parcel", lambda *args, **kwargs: None)
    client = TestClient(app)
    response = client.post("/api/analyze", json={"query": "140605_5.0041.99"})
    assert response.status_code == 200
    body = response.json()
    assert body["zone_geojson"] == {"type": "FeatureCollection", "features": []}
    assert body["zoning"]["available"] is False
    assert body["zoning"]["zone_geojson"]["features"] == []


def test_tenders_do_not_invent_listings(monkeypatch):
    class Broken:
        id = "broken"
        name = "Źródło niedostępne"

        def fetch(self):
            raise RuntimeError("brak odpowiedzi")

    class Known:
        id = "known"
        name = "BIP test"

        def fetch(self):
            return [
                {
                    "title": "Sprzedaż działki 140605_5.0041.26",
                    "url": "https://bip.example.pl/ogloszenie",
                    "source_name": "BIP test",
                    "price_total": 80000,
                    "area_m2": None,
                    "teryt": "140605_5.0041.26",
                    "deadline": "2027-01-20",
                    "county": "grójecki",
                }
            ]

    monkeypatch.setattr("app.tenders.PROVIDERS", [Known(), Broken()])
    from app.tenders import reset_tender_cache

    reset_tender_cache()
    client = TestClient(app)
    response = client.get("/api/tenders")
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["url"] == "https://bip.example.pl/ogloszenie"
    assert item["price_total"] == 80000
    assert item["teryt"] == "140605_5.0041.26"
    assert item["source_name"] == "BIP test"
    assert "otodom" not in item["url"]
    assert "olx" not in item["url"]
    assert body["errors"][0]["id"] == "broken"
    assert body["links"]
    assert any("KOWR" in link["title"] or "BIP" in link["title"] for link in body["links"])


def test_subscriber_list_is_not_public_and_bad_email_is_rejected():
    client = TestClient(app)
    missing = client.get("/api/subscribers")
    assert missing.status_code == 405
    assert "items" not in missing.json()
    rejected = client.post("/api/subscribers", json={"email": "nie-adres", "discount_threshold_pct": 30})
    assert rejected.status_code == 400
    assert "e-mail" in rejected.json()["detail"]


@pytest.fixture
def client():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")
    _wipe_test_rows()
    test_client = TestClient(app)
    yield test_client
    _wipe_test_rows()


def test_asking_price_shows_thirty_percent_discount_and_saves_subscriber(client):
    upsert_parcel(
        _summary("TEST_OFFER", rcn_median_per_m2=100),
        {
            "teryt": "TEST_OFFER",
            "valuation": {
                "ready": True,
                "n": 3,
                "median_per_m2": 100,
                "area_m2_used": 1000,
                "disclaimer": "orientacja, nie operat",
            },
            "area": {"ewid_m2": 5000},
            "filter_area_m2": 5000,
        },
        WKT,
    )
    upsert_parcel(
        _summary("TEST_THIN", rcn_median_per_m2=None, parcel_number="2"),
        {
            "teryt": "TEST_THIN",
            "valuation": {
                "ready": False,
                "n": 2,
                "median_per_m2": 100,
                "area_m2_used": 1000,
                "empty_note": "Za mało porównywalnych transakcji",
            },
            "area": {"ewid_m2": 1000},
        },
        WKT,
    )

    exact = client.post("/api/asking-price", json={"teryt": "TEST_OFFER", "asking_price_pln": 70000})
    assert exact.status_code == 200
    body = exact.json()
    assert body["saved"] is True
    assert body["asking_price_pln"] == 70000
    assert body["asking_per_m2"] == 70
    assert body["rcn_median_per_m2"] == 100
    assert body["discount_pct"] == 30
    assert body["threshold_pct"] == 30
    assert body["meets_threshold"] is True
    assert body["comparable"] is True
    assert "operat" in body["disclaimer"]

    again = client.get("/api/asking-price", params={"teryt": "TEST_OFFER"})
    assert again.status_code == 200
    assert again.json()["item"]["discount_pct"] == 30
    assert again.json()["item"]["meets_threshold"] is True

    missed = client.post("/api/asking-price", json={"teryt": " TEST_OFFER ", "asking_price_pln": 90000})
    assert missed.status_code == 200
    assert missed.json()["asking_per_m2"] == 90
    assert missed.json()["discount_pct"] == 10
    assert missed.json()["meets_threshold"] is False

    blocked = client.post("/api/asking-price", json={"teryt": "TEST_THIN", "asking_price_pln": 1000})
    assert blocked.status_code == 200
    blocked_body = blocked.json()
    assert blocked_body["comparable"] is False
    assert blocked_body["discount_pct"] is None
    assert blocked_body["meets_threshold"] is None
    assert blocked_body["rcn_median_per_m2"] is None

    missing = client.post("/api/asking-price", json={"teryt": "TEST_BRAK", "asking_price_pln": 1000})
    assert missing.status_code == 404

    saved = client.post(
        "/api/subscribers",
        json={
            "email": "Test-Offer@Example.com",
            "discount_threshold_pct": 30,
            "area": "powiat grójecki",
            "filters": {"min_area": 1000, "max_area": 20000, "require_road": True, "secret": "nie zapisuj"},
        },
    )
    assert saved.status_code == 200
    saved_body = saved.json()
    assert saved_body["ok"] is True
    assert saved_body["saved"] is True
    assert saved_body["updated"] is False
    assert saved_body["discount_threshold_pct"] == 30
    assert saved_body["area"] == "powiat grójecki"
    assert "zapisany" in saved_body["message"].lower()
    assert "items" not in saved_body
    assert "email" not in saved_body

    with connect() as conn:
        row = conn.execute(
            "SELECT email, discount_threshold_pct, area_label, filters FROM subscribers WHERE email = %s",
            ("test-offer@example.com",),
        ).fetchone()
    assert row["email"] == "test-offer@example.com"
    assert float(row["discount_threshold_pct"]) == 30
    assert row["area_label"] == "powiat grójecki"
    assert row["filters"]["min_area"] == 1000
    assert row["filters"]["require_road"] is True
    assert "secret" not in row["filters"]

    updated = client.post(
        "/api/subscribers",
        json={"email": "test-offer@example.com", "area": "powiat grójecki"},
    )
    assert updated.status_code == 200
    assert updated.json()["updated"] is True
    assert updated.json()["discount_threshold_pct"] == 30

    with connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM subscribers WHERE email = %s",
            ("test-offer@example.com",),
        ).fetchone()
    assert count["n"] == 1

    listed = client.get("/api/parcels")
    assert listed.status_code == 200
    blob = listed.text.lower()
    assert "test-offer@example.com" not in blob


def _wipe_test_rows():
    with connect() as conn:
        conn.execute("DELETE FROM parcels WHERE teryt LIKE 'TEST_%' OR teryt = '141804_5.0012.23/4'")
        conn.execute("DELETE FROM users WHERE email LIKE 'test-%@example.com'")
        conn.execute("DELETE FROM subscribers WHERE email LIKE 'test-%@example.com'")
        conn.execute("DELETE FROM private_listings WHERE title LIKE 'TEST_%' OR raw_excerpt LIKE 'TEST_%'")
        conn.commit()


def _summary(teryt, **overrides):
    base = {
        "teryt": teryt,
        "voivodeship": "mazowieckie",
        "county": "testowy",
        "commune": "Test",
        "precinct": "Test",
        "parcel_number": "26",
        "area_m2": 1000,
        "has_mpzp": False,
        "has_protected_soil": False,
        "direct_public_road_access": True,
        "neighbors_100m": 1,
        "rcn_median_per_m2": 100,
    }
    base.update(overrides)
    return base


class _Bot:
    def __init__(self):
        self.replies = []

    def send_message(self, chat_id, text):
        self.replies.append((chat_id, text))
        return {"message_id": len(self.replies)}


def _ready_parcel(teryt="TEST_TRIAL"):
    upsert_parcel(
        _summary(teryt, rcn_median_per_m2=100, county="powiat grójecki", commune="Grójec"),
        {
            "teryt": teryt,
            "voivodeship": "mazowieckie",
            "county": "powiat grójecki",
            "commune": "Grójec",
            "precinct": "Zakrzewska Wola",
            "valuation": {
                "ready": True,
                "n": 3,
                "median_per_m2": 100,
                "area_m2_used": 1000,
                "disclaimer": "orientacja, nie operat",
            },
            "area": {"ewid_m2": 1000},
            "road": {"direct_public_road_access": True},
            "soil": {"has_protected_soil_1_3": False},
            "flood": {"value": False},
            "natura": {"value": False},
        },
        WKT,
    )


def _signup(client, email, threshold=30):
    response = client.post(
        "/api/subscribers",
        json={"email": email, "discount_threshold_pct": threshold, "area": "powiat grójecki"},
    )
    assert response.status_code == 200, response.text
    _activate_trial(email)
    refreshed = client.get("/api/subscription", headers=_auth(response.json()["access_token"]))
    assert refreshed.status_code == 200, refreshed.text
    payload = response.json()
    payload.update(refreshed.json())
    payload["access_token"] = response.json()["access_token"]
    return payload


def _activate_trial(email):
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


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_signup_starts_seven_day_trial_and_does_not_extend_it(client):
    created = client.post(
        "/api/subscribers",
        json={"email": "Test-Trial@Example.com", "discount_threshold_pct": 30, "area": "powiat grójecki"},
    )
    assert created.status_code == 200, created.text
    first = created.json()
    assert first["updated"] is False
    assert "email" not in first
    assert first["access_token"]
    assert first["trial"]["active"] is False
    assert first["trial"]["state"] == "none"
    assert first["plan"]["plan_code"] == "free"
    assert "planem Darmowy" in first["message"] or "planie Darmowy" in first["message"]
    assert first["telegram"]["configured"] is False
    assert "nie jest jeszcze podłączony" in first["telegram"]["message"]

    with connect() as conn:
        row = conn.execute(
            """
            SELECT trial_started_at, trial_ends_at, access_token_hash, telegram_chat_id
            FROM subscribers
            WHERE email = %s
            """,
            ("test-trial@example.com",),
        ).fetchone()
        columns = conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = 'subscribers'
            """
        ).fetchall()
    names = {item["column_name"] for item in columns}
    assert "password" not in names
    assert "access_token" not in names
    assert row["access_token_hash"] == hash_secret(first["access_token"])
    assert row["access_token_hash"] != first["access_token"]
    assert row["telegram_chat_id"] is None
    assert row["trial_started_at"] is None
    assert row["trial_ends_at"] is None

    status = client.get("/api/subscription", headers=_auth(first["access_token"]))
    assert status.status_code == 200
    assert status.json()["trial"]["active"] is False
    assert "email" not in status.json()

    missing = client.get("/api/subscription")
    assert missing.status_code == 401

    second_response = client.post(
        "/api/subscribers",
        json={"email": "test-trial@example.com", "discount_threshold_pct": 25, "area": "powiat grójecki"},
    )
    assert second_response.status_code == 200, second_response.text
    second = second_response.json()
    assert second["updated"] is True
    assert second["trial"]["ends_at"] == first["trial"]["ends_at"]
    assert second["trial"]["started_at"] == first["trial"]["started_at"]
    assert second["plan"]["plan_code"] == "free"
    assert second["access_token"] != first["access_token"]
    assert client.get("/api/subscription", headers=_auth(first["access_token"])).status_code == 401
    current = client.get("/api/subscription", headers=_auth(second["access_token"]))
    assert current.status_code == 200
    assert current.json()["discount_threshold_pct"] == 25

    public = client.get("/api/telegram")
    assert public.status_code == 200
    assert public.json()["configured"] is False
    assert "nie jest jeszcze podłączony" in public.json()["message"]
    listed = client.get("/api/subscribers")
    assert listed.status_code == 405


def test_telegram_link_and_one_opportunity_message(client, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:test-token")
    monkeypatch.setenv("TELEGRAM_POLLING", "0")
    monkeypatch.setattr("app.main.bot_username", lambda: "RadarTestBot")
    sent = []

    def fake_deliver(chat_id, text):
        sent.append((chat_id, text))
        assert "123456:test-token" not in text
        return 41

    monkeypatch.setattr("app.notify.deliver", fake_deliver)
    _ready_parcel()
    saved = _signup(client, "test-tg@example.com", threshold=30)
    token = saved["access_token"]

    blocked = client.post("/api/telegram/link")
    assert blocked.status_code == 401

    link = client.post("/api/telegram/link", headers=_auth(token))
    assert link.status_code == 200
    body = link.json()
    assert body["configured"] is True
    assert body["code"]
    assert body["deep_link"] == f"https://t.me/RadarTestBot?start={body['code']}"
    assert "Start" in body["instruction"]
    assert "123456:test-token" not in link.text

    bot = _Bot()
    handle_update(
        {"update_id": 1, "message": {"text": f"/start {body['code']}", "chat": {"id": 777}}},
        bot,
    )
    assert bot.replies
    assert "powiązany" in bot.replies[-1][1]
    linked = client.get("/api/subscription", headers=_auth(token))
    assert linked.json()["telegram"]["linked"] is True
    assert "email" not in linked.json()

    again = _Bot()
    handle_update(
        {"update_id": 2, "message": {"text": f"/start {body['code']}", "chat": {"id": 778}}},
        again,
    )
    assert "już użyty" in again.replies[-1][1]
    still = client.get("/api/subscription", headers=_auth(token))
    assert still.json()["telegram"]["linked"] is True
    with connect() as conn:
        chat = conn.execute(
            "SELECT telegram_chat_id FROM subscribers WHERE email = %s",
            ("test-tg@example.com",),
        ).fetchone()
    assert chat["telegram_chat_id"] == 777

    offer = client.post("/api/asking-price", json={"teryt": "TEST_TRIAL", "asking_price_pln": 70000})
    assert offer.status_code == 200
    assert offer.json()["meets_threshold"] is True
    assert len(sent) == 1
    chat_id, text = sent[0]
    assert chat_id == 777
    assert "TEST_TRIAL" in text
    assert "70 000" in text
    assert "30%" in text
    assert "Rejestru Cen Nieruchomości" in text
    assert "nie operat szacunkowy" in text

    repeat = client.post("/api/asking-price", json={"teryt": "TEST_TRIAL", "asking_price_pln": 70000})
    assert repeat.status_code == 200
    assert len(sent) == 1

    other = client.post("/api/asking-price", json={"teryt": "TEST_TRIAL", "asking_price_pln": 50000})
    assert other.status_code == 200
    assert len(sent) == 2
    assert "50%" in sent[1][1]

    with connect() as conn:
        count = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM opportunity_notifications n
            JOIN subscribers s ON s.id = n.subscriber_id
            WHERE s.email = %s AND n.sent_at IS NOT NULL
            """,
            ("test-tg@example.com",),
        ).fetchone()
    assert count["n"] == 2


def test_opportunity_is_not_sent_without_trial_link_threshold_or_token(client, monkeypatch):
    sent = []
    monkeypatch.setattr("app.notify.deliver", lambda chat_id, text: sent.append((chat_id, text)) or 7)
    _ready_parcel("TEST_GATE")
    upsert_parcel(
        _summary("TEST_THIN_GATE", rcn_median_per_m2=None, parcel_number="2"),
        {
            "teryt": "TEST_THIN_GATE",
            "valuation": {"ready": False, "n": 2, "median_per_m2": 100, "area_m2_used": 1000},
            "area": {"ewid_m2": 1000},
        },
        WKT,
    )

    strict = _signup(client, "test-strict@example.com", threshold=40)
    loose = _signup(client, "test-loose@example.com", threshold=30)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:test-token")
    monkeypatch.setattr("app.main.bot_username", lambda: None)

    def link_chat(token, chat_id):
        response = client.post("/api/telegram/link", headers=_auth(token))
        assert response.status_code == 200
        code = response.json()["code"]
        assert response.json()["deep_link"] is None
        assert "Start" in response.json()["instruction"]
        handle_update(
            {"update_id": chat_id, "message": {"text": f"/start@{chat_id} {code}", "chat": {"id": chat_id}}},
            _Bot(),
        )

    link_chat(strict["access_token"], 501)
    link_chat(loose["access_token"], 502)

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    quiet = client.post("/api/asking-price", json={"teryt": "TEST_GATE", "asking_price_pln": 70000})
    assert quiet.status_code == 200
    assert sent == []

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:test-token")
    below = client.post("/api/asking-price", json={"teryt": "TEST_GATE", "asking_price_pln": 70000})
    assert below.status_code == 200
    assert below.json()["discount_pct"] == 30
    assert [item[0] for item in sent] == [502]
    assert "TEST_GATE" in sent[0][1]

    thin = client.post("/api/asking-price", json={"teryt": "TEST_THIN_GATE", "asking_price_pln": 1000})
    assert thin.status_code == 200
    assert thin.json()["comparable"] is False
    assert len(sent) == 1

    with connect() as conn:
        conn.execute(
            "UPDATE subscribers SET trial_ends_at = NOW() - INTERVAL '1 minute' WHERE email = %s",
            ("test-loose@example.com",),
        )
        conn.commit()
    ended = client.get("/api/subscription", headers=_auth(loose["access_token"]))
    assert ended.status_code == 200
    assert ended.json()["trial"]["active"] is False
    assert ended.json()["trial"]["days_remaining"] == 0
    assert "zakończył" in ended.json()["trial"]["message"]
    assert "nie są wysyłane" in ended.json()["trial"]["message"]

    after = client.post("/api/asking-price", json={"teryt": "TEST_GATE", "asking_price_pln": 40000})
    assert after.status_code == 200
    assert after.json()["discount_pct"] == 60
    assert [item[0] for item in sent] == [502, 501]
    assert "60%" in sent[1][1]
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT s.email, n.asking_price_pln
            FROM opportunity_notifications n
            JOIN subscribers s ON s.id = n.subscriber_id
            WHERE s.email IN ('test-loose@example.com', 'test-strict@example.com')
            ORDER BY s.email, n.asking_price_pln
            """
        ).fetchall()
    saved = {(row["email"], float(row["asking_price_pln"])) for row in rows}
    assert saved == {
        ("test-loose@example.com", 70000),
        ("test-strict@example.com", 40000),
    }


def test_failed_telegram_send_can_be_retried_once(client, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:test-token")
    monkeypatch.setattr("app.main.bot_username", lambda: "RadarTestBot")
    calls = {"n": 0}

    def flaky(chat_id, text):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TelegramError("Nie udało się połączyć z Telegramem.")
        return 9

    monkeypatch.setattr("app.notify.deliver", flaky)
    _ready_parcel("TEST_RETRY")
    saved = _signup(client, "test-retry@example.com")
    link = client.post("/api/telegram/link", headers=_auth(saved["access_token"]))
    handle_update(
        {
            "update_id": 9,
            "message": {"text": "/start " + link.json()["code"], "chat": {"id": 909}},
        },
        _Bot(),
    )
    first = client.post("/api/asking-price", json={"teryt": "TEST_RETRY", "asking_price_pln": 70000})
    assert first.status_code == 200
    assert calls["n"] == 1
    second = client.post("/api/asking-price", json={"teryt": "TEST_RETRY", "asking_price_pln": 70000})
    assert second.status_code == 200
    assert calls["n"] == 2
    third = client.post("/api/asking-price", json={"teryt": "TEST_RETRY", "asking_price_pln": 70000})
    assert third.status_code == 200
    assert calls["n"] == 2


def test_alert_skips_flood_and_foreign_area_but_keeps_empty_area(client, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:test-token")
    monkeypatch.setattr("app.main.bot_username", lambda: None)
    sent = []
    monkeypatch.setattr("app.notify.deliver", lambda chat_id, text: sent.append(chat_id) or 4)
    _ready_parcel("TEST_ALERT")
    flooded = {
        "teryt": "TEST_FLOOD",
        "voivodeship": "mazowieckie",
        "county": "powiat grójecki",
        "commune": "Grójec",
        "precinct": "Zakrzewska Wola",
        "valuation": {"ready": True, "n": 3, "median_per_m2": 100, "area_m2_used": 1000},
        "area": {"ewid_m2": 1000},
        "road": {"direct_public_road_access": True},
        "soil": {"has_protected_soil_1_3": False},
        "flood": {"value": True},
        "natura": {"value": False},
        "subdivision": {"status": "ok", "plots": 4},
    }
    upsert_parcel(_summary("TEST_FLOOD", rcn_median_per_m2=100, county="powiat grójecki"), flooded, WKT)

    def signup(email, area):
        response = client.post(
            "/api/subscribers",
            json={"email": email, "discount_threshold_pct": 30, "area": area},
        )
        assert response.status_code == 200, response.text
        _activate_trial(email)
        return response.json()

    def link(token, chat_id):
        response = client.post("/api/telegram/link", headers=_auth(token))
        code = response.json()["code"]
        handle_update(
            {"update_id": chat_id, "message": {"text": f"/start {code}", "chat": {"id": chat_id}}},
            _Bot(),
        )

    blank = signup("test-blank-area@example.com", "")
    other = signup("test-other-area@example.com", "powiat piaseczyński")
    link(blank["access_token"], 801)
    link(other["access_token"], 802)

    flood = client.post("/api/asking-price", json={"teryt": "TEST_FLOOD", "asking_price_pln": 70000})
    assert flood.status_code == 200
    assert flood.json()["meets_threshold"] is True
    assert sent == []

    ok = client.post("/api/asking-price", json={"teryt": "TEST_ALERT", "asking_price_pln": 70000, "extra_costs_pln": 0})
    assert ok.status_code == 200
    assert ok.json()["flip"]["ready"] is False
    assert sent == [801]
