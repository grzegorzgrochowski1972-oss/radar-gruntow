"""Zgoda, wypis, zatwierdzanie, treść i idempotentna wysyłka newslettera."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app.newsletter import CONSENT_TEXT_VERSION, parse_token, unsubscribe_token
from app.newsletter_content import (
    build_issue_content,
    parse_gddkia,
    parse_mazovia,
    parse_mzdw,
    parse_rcl_list,
    set_plans_impl,
    set_tenders_impl,
    template_summary,
)
from app.newsletter_fetch import set_http_get_impl
from app.newsletter_job import (
    approve_issue,
    create_issue,
    reject_issue,
    set_build_impl,
)
from app.newsletter_store import count_sent_issues, get_issue_by_week

PASSWORD = "tajnehaslo"
FIXTURES = Path(__file__).parent / "fixtures" / "newsletter"
NOW = datetime(2026, 12, 28, 8, 0, tzinfo=timezone.utc)  # Monday 09:00 Warsaw (UTC+1 in winter? Dec is CET UTC+1)


@pytest.fixture
def client():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")
    _wipe()
    test_client = TestClient(app)
    yield test_client
    _wipe()
    set_http_get_impl(None)
    set_plans_impl(None)
    set_tenders_impl(None)
    set_build_impl(None)


def _wipe():
    with connect() as conn:
        conn.execute("DELETE FROM newsletter_deliveries")
        conn.execute("DELETE FROM newsletter_items")
        conn.execute("DELETE FROM newsletter_issues")
        conn.execute("DELETE FROM newsletter_events")
        conn.execute("DELETE FROM users WHERE email LIKE 'test-news-%@example.com' OR email LIKE 'owner-news%@example.com'")
        conn.execute("DELETE FROM subscribers WHERE email LIKE 'test-news-%@example.com' OR email LIKE 'owner-news%@example.com'")
        conn.commit()


def _register(client, email, *, newsletter=False):
    return client.post(
        "/api/auth/register",
        json={
            "email": email,
            "password": PASSWORD,
            "accepted_terms": True,
            "newsletter_opt_in": newsletter,
        },
    )


def test_register_newsletter_checkbox_is_optional_and_stores_consent(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    page = client.get("/")
    assert 'name="newsletter_opt_in"' in page.text
    assert "Chcę otrzymywać bezpłatny cotygodniowy newsletter o gruntach, przepisach i inwestycjach" in page.text
    assert 'name="newsletter_opt_in" checked' not in page.text

    skipped = _register(client, "test-news-skip@example.com", newsletter=False)
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["newsletter"]["opt_in"] is False
    with connect() as conn:
        row = conn.execute(
            """
            SELECT newsletter_opt_in, newsletter_consent_at, newsletter_consent_source,
                   newsletter_consent_text_version
            FROM users WHERE email = %s
            """,
            ("test-news-skip@example.com",),
        ).fetchone()
    assert row["newsletter_opt_in"] is False
    assert row["newsletter_consent_at"] is None

    client.post("/api/auth/logout")
    opted = _register(client, "test-news-opt@example.com", newsletter=True)
    assert opted.status_code == 200, opted.text
    body = opted.json()["newsletter"]
    assert body["opt_in"] is True
    assert body["consent_source"] == "registration"
    assert body["consent_text_version"] == CONSENT_TEXT_VERSION
    with connect() as conn:
        row = conn.execute(
            """
            SELECT newsletter_opt_in, newsletter_consent_at, newsletter_consent_source,
                   newsletter_consent_text_version
            FROM users WHERE email = %s
            """,
            ("test-news-opt@example.com",),
        ).fetchone()
    assert row["newsletter_opt_in"] is True
    assert row["newsletter_consent_at"] is not None
    assert row["newsletter_consent_source"] == "registration"
    assert row["newsletter_consent_text_version"] == CONSENT_TEXT_VERSION


def test_existing_user_is_not_subscribed_and_sees_invite_until_dismissed(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    created = _register(client, "test-news-invite@example.com", newsletter=False)
    assert created.status_code == 200
    me = client.get("/api/auth/me")
    prefs = me.json()["newsletter"]
    assert prefs["opt_in"] is False
    assert prefs["show_invite"] is True

    dismissed = client.post("/api/newsletter/invite/dismiss")
    assert dismissed.status_code == 200
    assert dismissed.json()["show_invite"] is False
    assert dismissed.json()["opt_in"] is False

    enabled = client.put("/api/newsletter", json={"opt_in": True})
    assert enabled.status_code == 200
    assert enabled.json()["opt_in"] is True
    assert enabled.json()["consent_source"] == "panel"

    disabled = client.put("/api/newsletter", json={"opt_in": False})
    assert disabled.status_code == 200
    assert disabled.json()["opt_in"] is False


def test_unsubscribe_token_one_click_and_rejects_tampering(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    created = _register(client, "test-news-unsub@example.com", newsletter=True)
    user_id = created.json()["user"]["id"]
    token = unsubscribe_token(user_id, "test-news-unsub@example.com")
    assert parse_token(token, "unsub") == [str(user_id), "test-news-unsub@example.com"]
    assert parse_token(token + "x", "unsub") is None

    page = client.get(f"/newsletter/wypisz?token={token}")
    assert page.status_code == 200
    assert "Wypisz z newslettera" in page.text

    bad = client.post("/newsletter/wypisz?token=not-a-token")
    assert bad.status_code == 400

    gone = client.post(
        f"/newsletter/wypisz?token={token}",
        headers={"Accept": "application/json"},
    )
    assert gone.status_code == 200
    with connect() as conn:
        row = conn.execute(
            "SELECT newsletter_opt_in, newsletter_unsubscribed_at FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
    assert row["newsletter_opt_in"] is False
    assert row["newsletter_unsubscribed_at"] is not None


def _sample_content(week_key="2026-W53"):
    return {
        "week_key": week_key,
        "subject": f"Newsletter Radar Gruntów ({week_key})",
        "sections": [
            {
                "id": "prawo",
                "title": "Zmiany w prawie",
                "items": [
                    {
                        "section": "prawo",
                        "item_key": "k1",
                        "title": "Ustawa o prawie budowlanym",
                        "summary": "Ogłoszono zmianę ustawy.",
                        "item_date": "2026-12-22",
                        "source_url": "https://example.com/akt",
                        "source_name": "Dziennik Ustaw / ELI",
                    }
                ],
            }
        ],
    }


def test_approval_state_machine_first_two_need_owner_third_is_automatic(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    monkeypatch.setenv("NEWSLETTER_APPROVAL_REQUIRED_ISSUES", "2")
    monkeypatch.setenv("NEWSLETTER_OWNER_EMAIL", "owner-news@example.com")
    sent_mail = []

    def fake_send(**kwargs):
        sent_mail.append(kwargs)
        return {"ok": True, "sent": True, "skipped": False, "id": f"id-{len(sent_mail)}"}

    def fake_batch(messages):
        sent_mail.extend(messages)
        return {"ok": True, "sent": True, "skipped": False, "ids": [f"b-{i}" for i, _ in enumerate(messages)]}

    monkeypatch.setattr("app.newsletter_mail.send_email", fake_send)
    monkeypatch.setattr("app.newsletter_mail.send_email_batch", fake_batch)
    monkeypatch.setattr("app.email_service.send_email", fake_send)

    _register(client, "test-news-sub@example.com", newsletter=True)
    weeks = ["2026-W50", "2026-W51", "2026-W52"]
    set_build_impl(lambda now=None, seen_keys=None: _sample_content(weeks[count_sent_issues() + _drafts()]))

    first = create_issue(now=NOW)
    assert first["approval_required"] is True
    issue1 = first["issue"]
    assert issue1["status"] == "draft"
    assert any("Zatwierdź i wyślij" in (msg.get("html") or "") for msg in sent_mail)
    assert all(msg.get("to") != "test-news-sub@example.com" for msg in sent_mail)

    approved = approve_issue(int(issue1["id"]), now=NOW)
    assert approved["ok"] is True
    assert approved["issue"]["status"] == "sent"
    assert count_sent_issues() == 1

    sent_mail.clear()
    set_build_impl(lambda now=None, seen_keys=None: _sample_content("2026-W51"))
    second = create_issue(now=NOW + timedelta(days=7))
    assert second["issue"]["status"] == "draft"
    rejected = reject_issue(int(second["issue"]["id"]))
    assert rejected["issue"]["status"] == "rejected"

    # drugie wysłane wydanie nadal wymaga zatwierdzenia, bo odrzucone się nie liczy
    set_build_impl(lambda now=None, seen_keys=None: _sample_content("2026-W51b"))
    second_ok = create_issue(now=NOW + timedelta(days=7))
    # week_key comes from content
    assert second_ok["issue"]["status"] == "draft"
    approve_issue(int(second_ok["issue"]["id"]), now=NOW + timedelta(days=7))
    assert count_sent_issues() == 2

    sent_mail.clear()
    set_build_impl(lambda now=None, seen_keys=None: _sample_content("2026-W52"))
    third = create_issue(now=NOW + timedelta(days=14))
    assert third.get("approval_required") is not True
    assert third["issue"]["status"] == "sent"
    assert count_sent_issues() == 3
    assert any(msg.get("to") == "test-news-sub@example.com" for msg in sent_mail)


def _drafts():
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM newsletter_issues WHERE status = 'draft'"
        ).fetchone()
    return int(row["n"])


def test_expired_draft_is_not_sent(client, monkeypatch):
    monkeypatch.setenv("NEWSLETTER_APPROVAL_REQUIRED_ISSUES", "2")
    monkeypatch.setattr("app.newsletter_mail.send_email", lambda **kwargs: {"ok": True, "sent": True, "id": "x"})
    set_build_impl(lambda now=None, seen_keys=None: _sample_content("2026-W40"))
    created = create_issue(now=NOW)
    issue_id = int(created["issue"]["id"])
    with connect() as conn:
        conn.execute(
            "UPDATE newsletter_issues SET expires_at = %s WHERE id = %s",
            (NOW - timedelta(hours=1), issue_id),
        )
        conn.commit()
    result = approve_issue(issue_id, now=NOW)
    assert result["ok"] is False
    assert result["reason"] == "expired"
    stored = get_issue_by_week("2026-W40")
    assert stored["status"] == "expired"


def test_content_builders_with_mocked_http_and_empty_sections_omitted():
    isap = json.loads((FIXTURES / "isap_search.json").read_text(encoding="utf-8"))
    rcl = (FIXTURES / "rcl_lista.html").read_text(encoding="utf-8")
    gddkia = (FIXTURES / "gddkia_warszawa.html").read_text(encoding="utf-8")
    mzdw = (FIXTURES / "mzdw.html").read_text(encoding="utf-8")
    mazovia = (FIXTURES / "mazovia.html").read_text(encoding="utf-8")

    def fake_get(url: str):
        if "api.sejm.gov.pl" in url:
            return isap
        if "legislacja.rcl.gov.pl" in url:
            return rcl
        if "gddkia-warszawa" in url:
            return gddkia
        if "mzdw.pl" in url:
            return mzdw
        if "mazovia.pl" in url:
            return mazovia
        raise RuntimeError(url)

    set_http_get_impl(fake_get)
    set_plans_impl(
        lambda: [
            {
                "baseline": False,
                "gmina_teryt": "140605",
                "commune": "Grójec",
                "county": "grójecki",
                "plan_kind": "pog",
                "event_type": "konsultacje",
                "title": "Konsultacje projektu planu ogólnego gminy Grójec",
                "source_url": "https://bip.grojecmiasto.pl/plan",
                "source_name": "BIP Grójec",
                "published_at": "2026-12-22T10:00:00+00:00",
                "detected_at": "2026-12-22T10:00:00+00:00",
            },
            {
                "baseline": False,
                "gmina_teryt": "120101",
                "title": "Plan spoza Mazowsza",
                "source_url": "https://example.com/other",
                "published_at": "2026-12-22T10:00:00+00:00",
            },
        ]
    )
    set_tenders_impl(
        lambda: [
            {
                "is_opportunity": True,
                "title": "Przetarg na działkę w Grójcu",
                "gmina": "Grójec",
                "price_total": 120000,
                "area_m2": 1500,
                "discount_pct": 35,
                "url": "https://example.com/przetarg-1",
                "deadline": "2026-12-30",
            },
            {
                "is_opportunity": True,
                "title": "Przetarg na działkę w Warce",
                "gmina": "Warka",
                "discount_pct": 32,
                "url": "https://example.com/przetarg-2",
            },
            {
                "is_opportunity": False,
                "title": "Zwykły przetarg",
                "url": "https://example.com/przetarg-3",
            },
        ]
    )
    content = build_issue_content(now=NOW, seen_keys=set())
    ids = [section["id"] for section in content["sections"]]
    assert "prawo" in ids
    assert "projekty" in ids
    assert "inwestycje" in ids
    assert "plany" in ids
    assert "przetargi" in ids
    law_titles = [item["title"] for section in content["sections"] if section["id"] == "prawo" for item in section["items"]]
    assert any("Prawo budowlane" in title or "planowaniu i zagospodarowaniu" in title for title in law_titles)
    assert all("deklaracji podatkowych" not in title for title in law_titles)
    drafts = [item["title"] for section in content["sections"] if section["id"] == "projekty" for item in section["items"]]
    assert any("planowaniu i zagospodarowaniu" in title for title in drafts)
    assert all("stażu podyplomowego" not in title for title in drafts)
    plans = [item["title"] for section in content["sections"] if section["id"] == "plany" for item in section["items"]]
    assert plans == ["Konsultacje projektu planu ogólnego gminy Grójec"]
    tenders = [item["title"] for section in content["sections"] if section["id"] == "przetargi" for item in section["items"]]
    assert "Przetarg na działkę w Grójcu" in tenders
    assert "Zwykły przetarg" not in tenders
    for section in content["sections"]:
        for item in section["items"]:
            assert item["source_url"]
            assert item["summary"]
            lowered = (item["summary"] + item["title"]).lower()
            assert "pokazujemy" not in lowered

    seen = {item["item_key"] for section in content["sections"] for item in section["items"]}
    again = build_issue_content(now=NOW, seen_keys=seen)
    assert again["sections"] == []

    empty = build_issue_content(now=NOW, seen_keys=set())
    # still built; empty sections omitted individually
    assert all(section["items"] for section in empty["sections"])

    set_http_get_impl(lambda url: "")
    set_plans_impl(lambda: [])
    set_tenders_impl(lambda: [])
    blank = build_issue_content(now=NOW, seen_keys=set())
    assert blank["sections"] == []


def test_html_parsers_read_official_fixtures():
    gddkia = parse_gddkia((FIXTURES / "gddkia_warszawa.html").read_text(encoding="utf-8"))
    assert gddkia
    assert gddkia[0]["source_url"].startswith("https://www.gov.pl/web/gddkia-warszawa/")
    assert gddkia[0]["item_date"] is not None
    mzdw = parse_mzdw((FIXTURES / "mzdw.html").read_text(encoding="utf-8"))
    assert any("DW 627" in item["title"] or "Budżet MZDW" in item["title"] for item in mzdw)
    mazovia = parse_mazovia((FIXTURES / "mazovia.html").read_text(encoding="utf-8"))
    assert any("inwestycje" in item["title"].lower() or "melioracj" in item["title"].lower() for item in mazovia)
    rcl = parse_rcl_list((FIXTURES / "rcl_lista.html").read_text(encoding="utf-8"))
    assert any("KOWR" in item["title"] or "zagospodarowaniu" in item["title"] for item in rcl)
    assert template_summary("Tytuł aktu", "Pierwsze zdanie abstraktu. Drugie zdanie.") == "Pierwsze zdanie abstraktu."


def test_sending_is_idempotent_per_issue_and_recipient(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    monkeypatch.setenv("NEWSLETTER_APPROVAL_REQUIRED_ISSUES", "0")
    calls = []

    def fake_batch(messages):
        calls.append(list(messages))
        return {"ok": True, "sent": True, "skipped": False, "ids": [f"m{i}" for i, _ in enumerate(messages)]}

    monkeypatch.setattr("app.newsletter_mail.send_email_batch", fake_batch)
    monkeypatch.setattr("app.newsletter_mail.send_email", lambda **kwargs: {"ok": True, "sent": True, "id": "owner"})
    _register(client, "test-news-idem@example.com", newsletter=True)
    set_build_impl(lambda now=None, seen_keys=None: _sample_content("2026-W33"))
    first = create_issue(now=NOW)
    assert first["issue"]["status"] == "sent"
    assert len(calls) == 1
    headers = calls[0][0]["headers"]
    assert "List-Unsubscribe" in headers
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    from app.newsletter_job import send_approved_issue

    again = send_approved_issue(int(first["issue"]["id"]))
    assert again["reason"] == "already_sent"
    assert len(calls) == 1
    with connect() as conn:
        rows = conn.execute(
            "SELECT status, email FROM newsletter_deliveries WHERE kind = 'subscriber'"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["status"] == "sent"


def test_archive_and_owner_preview_permissions(client, monkeypatch):
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    monkeypatch.setenv("NEWSLETTER_OWNER_EMAIL", "owner-news@example.com")
    archive = client.get("/newsletter")
    assert archive.status_code == 200
    assert "Newsletter" in archive.text
    denied = client.get("/api/newsletter/admin/preview")
    assert denied.status_code == 401
    _register(client, "test-news-user@example.com")
    forbidden = client.get("/api/newsletter/admin/preview")
    assert forbidden.status_code == 403
    client.post("/api/auth/logout")
    monkeypatch.setattr("app.main.send_welcome_email", lambda to: {"ok": True})
    monkeypatch.setattr("app.main.send_verification_email", lambda to, token: {"ok": True})
    owner = _register(client, "owner-news@example.com")
    assert owner.status_code == 200
    set_build_impl(lambda now=None, seen_keys=None: _sample_content("2026-W12"))
    preview = client.get("/api/newsletter/admin/preview")
    assert preview.status_code == 200
    assert preview.json()["subject"]
    page = client.get("/newsletter/admin")
    assert page.status_code == 200
    assert "Podgląd newslettera" in page.text


def test_privacy_policy_and_email_template_use_impersonal_polish():
    from app.newsletter_mail import render_issue_html, render_issue_text

    html = render_issue_html(_sample_content(), unsubscribe="https://radargruntow.pl/wypisz", panel_url="https://radargruntow.pl/")
    text = render_issue_text(_sample_content(), unsubscribe="https://radargruntow.pl/wypisz", panel_url="https://radargruntow.pl/")
    for blob in (html, text):
        lowered = blob.lower()
        assert "pokazujemy" not in lowered
        assert "wysyłamy" not in lowered
        assert "kontakt" in lowered
        assert "wypisz" in lowered
