"""Bezpieczny renderer markdownu odpowiedzi AI."""

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app

ROOT = Path(__file__).resolve().parents[1]


def test_markdown_renderer_rules():
    subprocess.check_call(["node", str(ROOT / "tests" / "ai_markdown.test.js")], cwd=ROOT)


def test_markdown_script_is_linked_and_used():
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    assert "/static/ai-markdown.js" in page.text
    script = client.get("/static/ai-markdown.js")
    assert script.status_code == 200
    assert "renderAiMarkdown" in script.text
    assert "escapeHtml" in script.text
    ai = client.get("/static/ai.js")
    assert ai.status_code == 200
    body = ai.text
    assert "renderAiMarkdown(report.ai_summary)" in body
    assert "renderAiMarkdown(body.summary" in body
    assert "renderAiMarkdown(text)" in body
    assert "renderAiInline(item)" in body
    assert "renderAiMarkdown(body.message || body.assessment" in body
    voice = client.get("/static/ai-voice.js")
    assert "stripMarkdown" in voice.text
