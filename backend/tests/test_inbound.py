import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db, upsert_parcel, upsert_subscriber
from app.identity import hash_secret
from app.inbound_mail import (
    canonicalize_listing_url,
    detect_forwarding_confirmation,
    extract_listing_urls,
    unwrap_tracking_url,
)
from app.inbound_webhook import verify_resend_signature
from app.main import app
from app.trial import trial_window

FIXTURES = Path(__file__).parent / "fixtures" / "inbound"
WKT = "POLYGON((500000 400000,500010 400000,500010 400010,500000 400010,500000 400000))"
WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"inbound-test-secret-key-32b!").decode("ascii")


def test_unwrap_tracking_and_canonicalize_portal_urls():
    wrapped = (
        "https://click.otodom.pl/ls/click?url="
        "https%3A%2F%2Fwww.otodom.pl%2Fpl%2Foferta%2Fdzialka-piaseczno-ID4xyz.html"
    )
    unwrapped = unwrap_tracking_url(wrapped)
    assert unwrapped.startswith("https://www.otodom.pl/pl/oferta/")
    canonical = canonicalize_listing_url(
        "https://www.olx.pl/d/oferta/dzialka-budowlana-grojec-CID3-ID0abc.html?utm_source=alert"
    )
    assert "utm_source" not in canonical
    assert canonical.startswith("https://www.olx.pl/")


def test_extract_listing_urls_from_portal_fixtures():
    olx = extract_listing_urls(html=(FIXTURES / "olx_alert.html").read_text(encoding="utf-8"), text=None)
    assert len(olx) == 1
    assert "olx.pl/d/oferta/" in olx[0]
    otodom = extract_listing_urls(html=(FIXTURES / "otodom_alert.html").read_text(encoding="utf-8"), text=None)
    assert any("otodom.pl/pl/oferta/" in url for url in otodom)
    gratka = extract_listing_urls(html=None, text=(FIXTURES / "gratka_alert.txt").read_text(encoding="utf-8"))
    assert any("gratka.pl/" in url for url in gratka)
    morizon = extract_listing_urls(html=(FIXTURES / "morizon_alert.html").read_text(encoding="utf-8"), text=None)
    assert any("morizon.pl/oferta/" in url for url in morizon)


def test_gmail_forwarding_confirmation_extracts_code_and_link():
    text = (FIXTURES / "gmail_forwarding.txt").read_text(encoding="utf-8")
    found = detect_forwarding_confirmation(subject="Gmail Forwarding Confirmation", text=text, html=None)
    assert found is not None
    assert found["confirmation_code"] == "394857261"
    assert "mail.google.com" in (found["confirmation_url"] or "")
    assert found["provider"] == "gmail"


def test_resend_signature_accepts_valid_and_rejects_tampered():
    body = b'{"type":"email.received"}'
    msg_id = "msg_test_1"
    timestamp = str(int(time.time()))
    signature = _sign(body, msg_id, timestamp, WEBHOOK_SECRET)
    headers = {"svix-id": msg_id, "svix-timestamp": timestamp, "svix-signature": signature}
    assert verify_resend_signature(body, headers, secret=WEBHOOK_SECRET) is True
    assert verify_resend_signature(b'{"type":"email.received","x":1}', headers, secret=WEBHOOK_SECRET) is False
    old = str(int(time.time()) - 1000)
    old_sig = _sign(body, msg_id, old, WEBHOOK_SECRET)
    assert (
        verify_resend_signature(
            body,
            {"svix-id": msg_id, "svix-timestamp": old, "svix-signature": old_sig},
            secret=WEBHOOK_SECRET,
        )
        is False
    )


@pytest.fixture
def client(monkeypatch):
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")
    monkeypatch.setenv("RESEND_INBOUND_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setenv("INBOUND_MAIL_DOMAIN", "in.radargruntow.pl")
    _wipe()
    test_client = TestClient(app)
    yield test_client
    _wipe()


def test_mailbox_requires_premium_and_can_be_regenerated(client):
    denied = client.get("/api/inbound/mailbox")
    assert denied.status_code == 401

    token = _subscriber("alerty@example.com", threshold=30)
    headers = {"Authorization": f"Bearer {token}"}
    first = client.get("/api/inbound/mailbox", headers=headers)
    assert first.status_code == 200, first.text
    address = first.json()["address"]
    assert address.endswith("@in.radargruntow.pl")
    local = address.split("@", 1)[0]
    assert len(local) >= 24
    assert first.json()["instructions"]

    rotated = client.post("/api/inbound/mailbox/regenerate", headers=headers)
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["address"] != address
    assert rotated.json()["address"].endswith("@in.radargruntow.pl")


def test_webhook_rejects_bad_signature_and_unknown_address(client):
    body = json.dumps({"type": "email.received", "data": {"to": ["nobody@in.radargruntow.pl"]}}).encode()
    bad = client.post(
        "/api/inbound/email",
        content=body,
        headers={"svix-id": "msg_bad", "svix-timestamp": str(int(time.time())), "svix-signature": "v1,aaaa"},
    )
    assert bad.status_code == 401

    token = _subscriber("odbior@example.com")
    mailbox = client.get("/api/inbound/mailbox", headers={"Authorization": f"Bearer {token}"}).json()
    unknown = _post_webhook(
        client,
        {
            "type": "email.received",
            "data": {
                "email_id": "11111111-1111-1111-1111-111111111111",
                "to": ["ffffffffffffffffffffffffffffffff@in.radargruntow.pl"],
                "subject": "Alert",
                "html": "<p>brak</p>",
                "text": "brak",
            },
        },
    )
    assert unknown.status_code == 404
    assert mailbox["address"]


def test_inbound_olx_email_evaluates_opportunity_once(client, monkeypatch):
    _seed_parcel("149901_5.0001.26", commune="Grójec", county="powiat grójecki", median=100)
    token = _subscriber("okazja@example.com", threshold=25)
    headers = {"Authorization": f"Bearer {token}"}
    address = client.get("/api/inbound/mailbox", headers=headers).json()["address"]
    html = (FIXTURES / "olx_alert.html").read_text(encoding="utf-8")
    html = html.replace("Lokalizacja: Grójec, gmina Grójec, powiat grójecki", "TERYT 149901_5.0001.26\nLokalizacja: Grójec")

    sent = {"email": 0, "telegram": 0}

    def fake_email(to, item):
        sent["email"] += 1
        assert to == "okazja@example.com"
        assert item["discount_pct"] >= 25
        return {"ok": True, "sent": True}

    monkeypatch.setattr("app.inbound.send_inbound_listing_email", fake_email)
    monkeypatch.setattr("app.inbound.telegram_configured", lambda: False)
    monkeypatch.setattr("app.inbound._fetch_impl", lambda url: None)

    payload = {
        "type": "email.received",
        "data": {
            "email_id": "22222222-2222-2222-2222-222222222222",
            "to": [address],
            "subject": "Nowe ogłoszenia OLX",
            "html": html,
            "text": None,
        },
    }
    first = _post_webhook(client, payload)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["saved"] == 1
    assert body["alerts"] == 1
    assert sent["email"] == 1

    second = _post_webhook(
        client,
        {
            **payload,
            "data": {**payload["data"], "email_id": "33333333-3333-3333-3333-333333333333"},
        },
    )
    assert second.status_code == 200, second.text
    assert second.json()["saved"] == 0
    assert sent["email"] == 1

    listed = client.get("/api/listings", params={"only_private": "true"}, headers=headers)
    assert listed.status_code == 200
    items = [row for row in listed.json()["items"] if row.get("source_kind") == "email_alert"]
    assert items
    assert items[0]["source_label"] == "z powiadomień e-mail"
    assert items[0]["is_opportunity"] is True


def test_inbound_respects_user_threshold(client, monkeypatch):
    _seed_parcel("149901_5.0001.26", commune="Grójec", county="powiat grójecki", median=100)
    token = _subscriber("prog@example.com", threshold=40)
    headers = {"Authorization": f"Bearer {token}"}
    address = client.get("/api/inbound/mailbox", headers=headers).json()["address"]
    html = (FIXTURES / "olx_alert.html").read_text(encoding="utf-8")
    html = html.replace("Lokalizacja: Grójec, gmina Grójec, powiat grójecki", "TERYT 149901_5.0001.26\nLokalizacja: Grójec")
    sent = {"email": 0}
    monkeypatch.setattr(
        "app.inbound.send_inbound_listing_email",
        lambda to, item: sent.__setitem__("email", sent["email"] + 1) or {"ok": True, "sent": True},
    )
    monkeypatch.setattr("app.inbound._fetch_impl", lambda url: None)
    response = _post_webhook(
        client,
        {
            "type": "email.received",
            "data": {
                "email_id": "44444444-4444-4444-4444-444444444444",
                "to": [address],
                "subject": "Alert OLX",
                "html": html,
            },
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["saved"] == 1
    assert response.json()["alerts"] == 0
    assert sent["email"] == 0
    listed = client.get("/api/listings", params={"only_private": "false"}, headers=headers)
    item = next(row for row in listed.json()["items"] if row.get("source_kind") == "email_alert")
    assert item["discount_pct"] == 30
    assert item["is_opportunity"] is False


def test_gmail_confirmation_is_shown_in_mailbox(client):
    token = _subscriber("gmail@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    address = client.get("/api/inbound/mailbox", headers=headers).json()["address"]
    text = (FIXTURES / "gmail_forwarding.txt").read_text(encoding="utf-8")
    response = _post_webhook(
        client,
        {
            "type": "email.received",
            "data": {
                "email_id": "55555555-5555-5555-5555-555555555555",
                "to": [address],
                "subject": "Gmail Forwarding Confirmation",
                "text": text,
            },
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["confirmation"] is True
    mailbox = client.get("/api/inbound/mailbox", headers=headers).json()
    assert mailbox["confirmations"]
    assert mailbox["confirmations"][0]["confirmation_code"] == "394857261"


def test_fetch_failure_falls_back_to_email_snippet(client, monkeypatch):
    token = _subscriber("snippet@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    address = client.get("/api/inbound/mailbox", headers=headers).json()["address"]
    monkeypatch.setattr("app.inbound._fetch_impl", lambda url: None)
    html = (FIXTURES / "morizon_alert.html").read_text(encoding="utf-8")
    response = _post_webhook(
        client,
        {
            "type": "email.received",
            "data": {
                "email_id": "66666666-6666-6666-6666-666666666666",
                "to": [address],
                "subject": "Alert Morizon",
                "html": html,
            },
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["saved"] == 1
    listed = client.get("/api/listings", params={"only_private": "false"}, headers=headers)
    item = next(row for row in listed.json()["items"] if row.get("portal") == "Morizon")
    assert item["price_pln"] == 320000
    assert item["area_m2"] == 1500
    assert item["source_label"] == "z powiadomień e-mail"


def test_expired_plan_cannot_open_mailbox(client):
    started = datetime.now(timezone.utc) - timedelta(days=20)
    ended = datetime.now(timezone.utc) - timedelta(days=10)
    token_hash = hash_secret("expired-token")
    upsert_subscriber("wygasly@example.com", 30, None, None, token_hash, started, ended)
    response = client.get("/api/inbound/mailbox", headers={"Authorization": "Bearer expired-token"})
    assert response.status_code == 403


def _post_webhook(client, payload):
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    msg_id = "msg_" + hashlib.sha256(raw).hexdigest()[:16]
    timestamp = str(int(time.time()))
    signature = _sign(raw, msg_id, timestamp, WEBHOOK_SECRET)
    return client.post(
        "/api/inbound/email",
        content=raw,
        headers={
            "content-type": "application/json",
            "svix-id": msg_id,
            "svix-timestamp": timestamp,
            "svix-signature": signature,
        },
    )


def _sign(body: bytes, msg_id: str, timestamp: str, secret: str) -> str:
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = msg_id.encode("utf-8") + b"." + timestamp.encode("utf-8") + b"." + body
    digest = hmac.new(key, signed, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode("ascii")


def _subscriber(email: str, threshold: float = 30) -> str:
    started, ends = trial_window()
    token = email.split("@", 1)[0] + "-token-value-32chars!!"
    upsert_subscriber(email, threshold, None, None, hash_secret(token), started, ends)
    return token


def _seed_parcel(teryt, *, commune, county, median):
    upsert_parcel(
        {
            "teryt": teryt,
            "voivodeship": "mazowieckie",
            "county": county,
            "commune": commune,
            "precinct": "Test",
            "parcel_number": "26",
            "area_m2": 1000,
            "has_mpzp": False,
            "has_protected_soil": False,
            "direct_public_road_access": True,
            "neighbors_100m": 1,
            "rcn_median_per_m2": median,
        },
        {
            "teryt": teryt,
            "commune": commune,
            "county": county,
            "valuation": {
                "ready": True,
                "n": 3,
                "median_per_m2": median,
                "area_m2_used": 1000,
            },
            "area": {"ewid_m2": 1000},
        },
        WKT,
    )


def _wipe():
    with connect() as conn:
        conn.execute("DELETE FROM inbound_listing_alerts")
        conn.execute("DELETE FROM inbound_receipts")
        conn.execute("DELETE FROM inbound_confirmations")
        conn.execute("DELETE FROM inbound_mailboxes")
        conn.execute("DELETE FROM private_listings WHERE source_kind = 'email_alert' OR title ILIKE '%Grójec%' OR title ILIKE '%Konstancin%' OR title ILIKE '%Piaseczno%'")
        conn.execute(
            """
            DELETE FROM subscribers
            WHERE email IN (
                'alerty@example.com', 'odbior@example.com', 'okazja@example.com',
                'prog@example.com', 'gmail@example.com', 'snippet@example.com',
                'wygasly@example.com'
            )
            """
        )
        conn.execute("DELETE FROM parcels WHERE teryt LIKE '149901_%'")
        conn.commit()
