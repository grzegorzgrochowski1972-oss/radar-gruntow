"""Identyfikatory TERYT ze znakiem / oraz odpowiedzi 404 dla nieznanych ścieżek API."""

import pytest
from fastapi.testclient import TestClient

from app.db import init_db, upsert_parcel
from app.main import app

SLASH_TERYT = "141804_5.0012.23/4"
WKT = "POLYGON((500000 400000,500010 400000,500010 400010,500000 400010,500000 400000))"


def _summary(teryt):
    return {
        "teryt": teryt,
        "voivodeship": "mazowieckie",
        "county": "piaseczyński",
        "commune": "Piaseczno",
        "precinct": "Głosków",
        "parcel_number": "23/4",
        "area_m2": 14581,
        "has_mpzp": False,
        "has_protected_soil": False,
        "direct_public_road_access": True,
        "neighbors_100m": 1,
        "rcn_median_per_m2": 100,
    }


def _report(teryt):
    return {
        "teryt": teryt,
        "parcel_number": "23/4",
        "valuation": {
            "ready": True,
            "n": 3,
            "median_per_m2": 100,
            "area_m2_used": 14581,
            "disclaimer": "orientacja, nie operat",
        },
        "area": {"ewid_m2": 14581},
        "filter_area_m2": 14581,
    }


@pytest.fixture
def client():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")
    upsert_parcel(_summary(SLASH_TERYT), _report(SLASH_TERYT), WKT)
    test_client = TestClient(app)
    yield test_client
    from app.db import connect

    with connect() as conn:
        conn.execute("DELETE FROM asking_prices WHERE teryt = %s", (SLASH_TERYT,))
        conn.execute("DELETE FROM parcels WHERE teryt = %s", (SLASH_TERYT,))
        conn.commit()


def _assert_json_parcel(response):
    assert response.status_code == 200, response.text
    assert "application/json" in response.headers.get("content-type", "")
    assert "<!DOCTYPE" not in response.text
    assert response.json()["teryt"] == SLASH_TERYT


def test_saved_parcel_query_accepts_slash_and_encoded_slash(client):
    literal = client.get("/api/parcel?teryt=141804_5.0012.23/4")
    _assert_json_parcel(literal)

    encoded = client.get("/api/parcel?teryt=141804_5.0012.23%2F4")
    _assert_json_parcel(encoded)

    params = client.get("/api/parcel", params={"teryt": SLASH_TERYT})
    _assert_json_parcel(params)


def test_saved_parcel_path_accepts_slash_and_encoded_slash(client):
    literal = client.get("/api/parcel/141804_5.0012.23/4")
    _assert_json_parcel(literal)

    encoded = client.get("/api/parcel/141804_5.0012.23%2F4")
    _assert_json_parcel(encoded)


def test_asking_price_query_and_path_accept_slash_ids(client):
    saved = client.post(
        "/api/asking-price",
        json={"teryt": SLASH_TERYT, "asking_price_pln": 70000},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["asking_price_pln"] == 70000

    query = client.get("/api/asking-price?teryt=141804_5.0012.23/4")
    assert query.status_code == 200, query.text
    assert query.json()["item"]["teryt"] == SLASH_TERYT

    encoded_query = client.get("/api/asking-price?teryt=141804_5.0012.23%2F4")
    assert encoded_query.status_code == 200, encoded_query.text
    assert encoded_query.json()["item"]["teryt"] == SLASH_TERYT

    path = client.get("/api/asking-price/141804_5.0012.23/4")
    assert path.status_code == 200, path.text
    assert path.json()["item"]["teryt"] == SLASH_TERYT

    encoded_path = client.get("/api/asking-price/141804_5.0012.23%2F4")
    assert encoded_path.status_code == 200, encoded_path.text
    assert encoded_path.json()["item"]["teryt"] == SLASH_TERYT


def test_analyze_keeps_slash_parcel_id(monkeypatch):
    seen = {}

    def fake_lookup(query=None, lon=None, lat=None):
        seen["query"] = query
        return {
            "teryt": SLASH_TERYT,
            "parcel_number": "23/4",
            "wkt": WKT,
            "geojson": {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": []}, "properties": {}},
        }

    monkeypatch.setattr("app.main.lookup", fake_lookup)
    monkeypatch.setattr("app.main.upsert_parcel", lambda *args, **kwargs: None)
    client = TestClient(app)
    response = client.post("/api/analyze", json={"query": SLASH_TERYT})
    assert response.status_code == 200, response.text
    assert "application/json" in response.headers.get("content-type", "")
    assert seen["query"] == SLASH_TERYT
    assert response.json()["teryt"] == SLASH_TERYT

    encoded = client.post("/api/analyze", json={"query": "141804_5.0012.23%2F4"})
    assert encoded.status_code == 200, encoded.text
    assert seen["query"] == SLASH_TERYT


def test_unknown_api_routes_return_json_404_not_html():
    client = TestClient(app)
    for path in ("/api/does-not-exist", "/api/parcel-missing", "/api/foo/bar"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert "application/json" in response.headers.get("content-type", "")
        assert "<!DOCTYPE" not in response.text
        assert "<html" not in response.text.lower()
        payload = response.json()
        assert "detail" in payload
        assert isinstance(payload["detail"], str)

    posted = client.post("/api/unknown-endpoint", json={"query": SLASH_TERYT})
    assert posted.status_code == 404
    assert "application/json" in posted.headers.get("content-type", "")
    assert "<!DOCTYPE" not in posted.text
    assert "detail" in posted.json()


def test_homepage_stays_html_while_unknown_api_is_json():
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    assert "<!DOCTYPE html>" in page.text
    missing = client.get("/api/no-such-route")
    assert missing.status_code == 404
    assert missing.headers.get("content-type", "").startswith("application/json")
