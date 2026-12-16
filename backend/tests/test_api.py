from fastapi.testclient import TestClient

from app.main import app


def test_analyze_requires_a_query_or_a_click():
    client = TestClient(app)
    response = client.post("/api/analyze", json={})
    assert response.status_code == 400


def test_tenders_do_not_invent_listings():
    client = TestClient(app)
    response = client.get("/api/tenders")
    assert response.status_code == 200
    body = response.json()
    assert body["items"] == []
    assert "KOWR" in body["message"] or "przetarg" in body["message"].lower() or "BIP" in body["message"]
