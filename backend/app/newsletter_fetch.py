"""Pobieranie oficjalnych źródeł newslettera z poszanowaniem robots.txt."""

from __future__ import annotations

import logging
import threading
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from app.config import HTTP_TIMEOUT, USER_AGENT
from app.tender_enrich import wait_for_host
from app.tenders import TENDER_USER_AGENT

log = logging.getLogger(__name__)

NEWSLETTER_USER_AGENT = TENDER_USER_AGENT or USER_AGENT
_robots: dict[str, RobotFileParser | None] = {}
_robots_lock = threading.Lock()
_http_get_impl = None


class NewsletterFetchError(RuntimeError):
    """Źródło nie oddało treści."""


def set_http_get_impl(impl) -> None:
    global _http_get_impl
    _http_get_impl = impl


def reset_fetch_state() -> None:
    _robots.clear()


def fetch_text(url: str, *, accept: str | None = None, timeout: float | None = None) -> str:
    response = fetch_response(url, accept=accept, timeout=timeout)
    response.encoding = response.encoding or "utf-8"
    return response.text


def fetch_json(url: str, *, timeout: float | None = None):
    response = fetch_response(url, accept="application/json", timeout=timeout)
    return response.json()


def fetch_response(url: str, *, accept: str | None = None, timeout: float | None = None) -> httpx.Response:
    if _http_get_impl is not None:
        result = _http_get_impl(url)
        if isinstance(result, Exception):
            raise NewsletterFetchError(str(result)) from result
        if isinstance(result, httpx.Response):
            return result
        if isinstance(result, (dict, list)):
            return httpx.Response(200, json=result, request=httpx.Request("GET", url))
        text = "" if result is None else str(result)
        return httpx.Response(200, text=text, request=httpx.Request("GET", url))
    _respect_robots(url)
    wait_for_host(url)
    headers = {
        "User-Agent": NEWSLETTER_USER_AGENT,
        "Accept": accept
        or "text/html,application/xhtml+xml,application/rss+xml,application/json,application/xml,text/xml,*/*",
    }
    try:
        with httpx.Client(
            timeout=timeout or max(HTTP_TIMEOUT, 20),
            follow_redirects=True,
            headers=headers,
        ) as client:
            response = client.get(url)
    except httpx.TimeoutException as exc:
        raise NewsletterFetchError(f"{url} nie odpowiedziało w czasie.") from exc
    except httpx.HTTPError as exc:
        raise NewsletterFetchError(f"{url} nie odpowiedziało: {exc}") from exc
    if response.status_code in {401, 403, 429}:
        raise NewsletterFetchError(
            f"{url} zablokowało automatyczne pobranie (HTTP {response.status_code})."
        )
    if response.status_code != 200:
        raise NewsletterFetchError(f"{url} zwróciło HTTP {response.status_code}.")
    if not response.content:
        raise NewsletterFetchError(f"{url} zwróciło pustą odpowiedź.")
    return response


def _respect_robots(url: str) -> None:
    parsed = urlparse(url)
    host = f"{parsed.scheme}://{parsed.netloc}"
    with _robots_lock:
        known = host in _robots
        parser = _robots.get(host)
    if not known:
        parser = RobotFileParser()
        robots_url = host + "/robots.txt"
        try:
            wait_for_host(robots_url)
            with httpx.Client(
                timeout=4,
                follow_redirects=True,
                headers={"User-Agent": NEWSLETTER_USER_AGENT},
            ) as client:
                response = client.get(robots_url)
            if response.status_code == 200 and response.text and "<html" not in response.text[:80].lower():
                parser.parse(response.text.splitlines())
            else:
                parser = None
        except Exception:
            parser = None
        with _robots_lock:
            _robots[host] = parser
    if parser is None:
        return
    if not parser.can_fetch(NEWSLETTER_USER_AGENT, url):
        raise NewsletterFetchError(f"{url} jest wyłączone w robots.txt.")
