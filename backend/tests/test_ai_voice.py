"""Głos AI: przygotowanie tekstu do odsłuchu i obecność skryptu."""

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app

ROOT = Path(__file__).resolve().parents[1]


def test_voice_text_rules():
    subprocess.check_call(["node", str(ROOT / "tests" / "ai_voice.test.js")], cwd=ROOT)


def test_voice_script_is_linked_and_polish():
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    assert "/static/ai-voice.js" in page.text
    script = client.get("/static/ai-voice.js")
    assert script.status_code == 200
    body = script.text
    assert "pl-PL" in body
    assert "Podyktuj pytanie" in body
    assert "Odsłuchaj odpowiedź" in body
    assert "Trwa nasłuch" in body
    assert "Mikrofon jest niedostępny w tej przeglądarce" in body
    assert "interimResults" in body
    assert "voice-mic-icon" in body
    assert "<svg" in body
