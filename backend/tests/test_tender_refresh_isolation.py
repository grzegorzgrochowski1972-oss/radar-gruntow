"""Odświeżanie przetargów nie może blokować żądań WWW."""

import threading
import time

from fastapi.testclient import TestClient

from app.main import app
from app.tenders import (
    _backoff_reason,
    _remember_backoff,
    refresh_tenders,
    reset_tender_cache,
)


def test_status_returns_cached_json_without_refresh(monkeypatch):
    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        raise AssertionError("status nie powinien odświeżać przetargów")

    monkeypatch.setattr("app.tenders.refresh_tenders", boom)
    client = TestClient(app)
    first = client.get("/api/status")
    second = client.get("/api/status")
    assert first.status_code == 200
    assert first.headers["content-type"].startswith("application/json")
    assert first.json()["ok"] is True
    assert first.json()["region"]["gminy"] == 314
    assert second.json()["bip"]["gminy_total"] == 314
    assert calls["n"] == 0


def test_failed_source_is_not_retried_within_a_day():
    reset_tender_cache()
    _remember_backoff("gmina-test", "SSL CERTIFICATE_VERIFY_FAILED")
    assert _backoff_reason("gmina-test")
    reset_tender_cache()
    assert _backoff_reason("gmina-test") is None


def test_web_requests_stay_fast_during_refresh(monkeypatch):
    started = threading.Event()
    release = threading.Event()

    class Slow:
        id = "slow-source"
        name = "Wolne źródło"
        url = "https://example.test/bip"

        def fetch(self):
            started.set()
            release.wait(timeout=5)
            return []

    monkeypatch.setattr("app.tenders.PROVIDERS", [Slow(), Slow()])
    reset_tender_cache()
    worker = threading.Thread(target=refresh_tenders, kwargs={"wait": True}, daemon=True)
    worker.start()
    assert started.wait(timeout=2)
    client = TestClient(app)
    samples = []
    for path in ("/api/health", "/api/status", "/", "/api/health", "/api/status"):
        began = time.perf_counter()
        response = client.get(path)
        samples.append(time.perf_counter() - began)
        assert response.status_code == 200
        if path.startswith("/api/"):
            assert response.headers["content-type"].startswith("application/json")
    release.set()
    worker.join(timeout=3)
    assert max(samples) < 0.75, samples
    reset_tender_cache()
