"""Wysyłka transakcyjna: Resend albo bezpieczne pominięcie bez klucza."""

from app.email_service import send_email, send_password_reset_email, send_welcome_email


def test_missing_resend_key_skips_without_raising(monkeypatch, caplog):
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    with caplog.at_level("WARNING"):
        result = send_welcome_email("osoba@example.com")
    assert result["ok"] is False
    assert result["sent"] is False
    assert result["skipped"] is True
    assert result["reason"] == "missing_api_key"
    assert "RESEND_API_KEY" in caplog.text
    assert "reset_token" not in caplog.text


def test_reset_email_uses_public_base_url_and_does_not_log_token(monkeypatch, caplog):
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://radargruntow.pl")
    with caplog.at_level("WARNING"):
        result = send_password_reset_email("osoba@example.com", "sekretny-token-resetu")
    assert result["skipped"] is True
    assert "sekretny-token-resetu" not in caplog.text


def test_resend_http_call_sends_polish_welcome(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    monkeypatch.setenv("EMAIL_FROM", "Radar Gruntów <kontakt@radargruntow.pl>")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://radargruntow.pl")
    captured = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"id": "email_123"}

    class FakeClient:
        def __init__(self, timeout=None):
            captured["timeout"] = timeout

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return FakeResponse()

    monkeypatch.setattr("app.email_service.httpx.Client", FakeClient)
    result = send_welcome_email("osoba@example.com")
    assert result["ok"] is True
    assert result["sent"] is True
    assert result["id"] == "email_123"
    assert captured["url"] == "https://api.resend.com/emails"
    assert captured["headers"]["Authorization"] == "Bearer re_test_key"
    payload = captured["json"]
    assert payload["from"] == "Radar Gruntów <kontakt@radargruntow.pl>"
    assert payload["to"] == ["osoba@example.com"]
    assert "Konto zostało utworzone" in payload["html"]
    assert "planem Darmowy" in payload["text"] or "planie Darmowy" in payload["text"]
    assert "Link aktywacyjny został wysłany" in payload["text"]
    lowered = (payload["html"] + payload["text"]).lower()
    assert "wysłaliśmy" not in lowered
    assert "utworzyłem" not in lowered


def test_resend_reset_email_contains_token_link(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://radargruntow.pl")
    captured = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"id": "email_reset"}

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured["json"] = json
            return FakeResponse()

    monkeypatch.setattr("app.email_service.httpx.Client", FakeClient)
    result = send_password_reset_email("osoba@example.com", "abcTOKEN123")
    assert result["sent"] is True
    payload = captured["json"]
    assert "https://radargruntow.pl/?reset_token=abcTOKEN123" in payload["text"]
    assert "60 minut" in payload["text"]
    assert "został wysłany" not in payload["text"] or "Link do zmiany hasła" in payload["html"]


def test_send_email_reports_provider_error(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")

    class FakeResponse:
        status_code = 422

        def json(self):
            return {"message": "invalid"}

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            return FakeResponse()

    monkeypatch.setattr("app.email_service.httpx.Client", FakeClient)
    result = send_email(to="osoba@example.com", subject="Test", html="<p>x</p>", text="x")
    assert result["ok"] is False
    assert result["reason"] == "provider_error"
