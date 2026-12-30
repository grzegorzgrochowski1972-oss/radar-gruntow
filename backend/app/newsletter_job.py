"""Harmonogram, zatwierdzanie i wysyłka cotygodniowego newslettera."""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.config import newsletter_approval_required_issues, newsletter_owner_email, public_base_url
from app.newsletter import approve_url, list_subscribers, reject_url
from app.newsletter_content import build_issue_content, week_bounds
from app.newsletter_mail import (
    render_issue_html,
    render_issue_text,
    render_owner_preview,
    send_issue_to_subscribers,
    send_owner_message,
)
from app.newsletter_store import (
    DRAFT_TTL,
    count_sent_issues,
    expire_stale_drafts,
    get_issue,
    get_issue_by_week,
    save_issue,
    seen_item_keys,
    update_issue_status,
)

log = logging.getLogger(__name__)

_WARSAW = ZoneInfo("Europe/Warsaw")
_LOOP_SECONDS = 60
_thread: threading.Thread | None = None
_lock = threading.Lock()
_build_impl = None
_now_impl = None


def set_build_impl(impl) -> None:
    global _build_impl
    _build_impl = impl


def set_now_impl(impl) -> None:
    global _now_impl
    _now_impl = impl


def _now() -> datetime:
    if _now_impl is not None:
        return _now_impl()
    return datetime.now(timezone.utc)


def start_newsletter_scheduler() -> None:
    if os.environ.get("NEWSLETTER_BACKGROUND", "1") == "0":
        return
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        _thread = threading.Thread(target=_loop, name="newsletter-weekly", daemon=True)
        _thread.start()


def approval_required() -> bool:
    return count_sent_issues() < newsletter_approval_required_issues()


def preview_next_issue(*, now: datetime | None = None) -> dict[str, Any]:
    current = now or _now()
    content = _build_content(current)
    html = render_issue_html(
        content,
        unsubscribe=f"{public_base_url()}/newsletter",
        panel_url=f"{public_base_url()}/",
    )
    text = render_issue_text(
        content,
        unsubscribe=f"{public_base_url()}/newsletter",
        panel_url=f"{public_base_url()}/",
    )
    return {
        "week_key": content["week_key"],
        "subject": content["subject"],
        "content": content,
        "html": html,
        "text": text,
        "approval_required": approval_required(),
        "sent_issues": count_sent_issues(),
    }


def run_weekly_newsletter(*, now: datetime | None = None, force: bool = False) -> dict[str, Any]:
    current = now or _now()
    expire_stale_drafts(current)
    local = current.astimezone(_WARSAW)
    if not force and not _is_monday_morning(local):
        return {"ok": True, "skipped": True, "reason": "not_scheduled"}
    _, _, week_key = week_bounds(current)
    existing = get_issue_by_week(week_key)
    if existing and existing.get("status") in {"draft", "approved", "sending", "sent"}:
        if existing.get("status") == "approved":
            return send_approved_issue(int(existing["id"]))
        if existing.get("status") == "sending":
            return send_approved_issue(int(existing["id"]))
        return {"ok": True, "issue": existing, "skipped": True, "reason": "already_exists"}
    return create_issue(now=current)


def create_issue(*, now: datetime | None = None) -> dict[str, Any]:
    current = now or _now()
    content = _serialize_content(_build_content(current))
    html = render_issue_html(
        content,
        unsubscribe=f"{public_base_url()}/newsletter",
        panel_url=f"{public_base_url()}/",
    )
    text = render_issue_text(
        content,
        unsubscribe=f"{public_base_url()}/newsletter",
        panel_url=f"{public_base_url()}/",
    )
    needs_approval = approval_required()
    status = "draft" if needs_approval else "approved"
    expires = (current + DRAFT_TTL) if needs_approval else None
    issue = save_issue(
        week_key=content["week_key"],
        status=status,
        subject=content["subject"],
        html=html,
        text_body=text,
        content=content,
        approval_required=needs_approval,
        expires_at=expires,
    )
    if needs_approval:
        _send_owner_preview(issue)
        return {"ok": True, "issue": get_issue(int(issue["id"])), "approval_required": True}
    update_issue_status(int(issue["id"]), "approved", approved_at=current)
    return send_approved_issue(int(issue["id"]))


def approve_issue(issue_id: int, *, now: datetime | None = None) -> dict[str, Any]:
    current = now or _now()
    expire_stale_drafts(current)
    issue = get_issue(issue_id)
    if not issue:
        return {"ok": False, "reason": "missing"}
    if issue["status"] == "expired":
        return {"ok": False, "reason": "expired", "issue": issue}
    if issue["status"] == "rejected":
        return {"ok": False, "reason": "rejected", "issue": issue}
    if issue["status"] == "sent":
        return {"ok": True, "reason": "already_sent", "issue": issue}
    if issue["status"] == "draft":
        expires = issue.get("expires_at")
        if expires:
            stamp = datetime.fromisoformat(str(expires).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            if stamp < current:
                update_issue_status(issue_id, "expired")
                return {"ok": False, "reason": "expired", "issue": get_issue(issue_id)}
        update_issue_status(issue_id, "approved", approved_at=current)
    return send_approved_issue(issue_id)


def reject_issue(issue_id: int) -> dict[str, Any]:
    issue = get_issue(issue_id)
    if not issue:
        return {"ok": False, "reason": "missing"}
    if issue["status"] not in {"draft", "approved"}:
        return {"ok": False, "reason": "not_draft", "issue": issue}
    updated = update_issue_status(issue_id, "rejected")
    return {"ok": True, "issue": updated}


def send_approved_issue(issue_id: int) -> dict[str, Any]:
    issue = get_issue(issue_id)
    if not issue:
        return {"ok": False, "reason": "missing"}
    if issue["status"] == "sent":
        return {"ok": True, "reason": "already_sent", "issue": issue}
    if issue["status"] not in {"approved", "sending"}:
        return {"ok": False, "reason": "not_approved", "issue": issue}
    update_issue_status(issue_id, "sending", sending_at=_now())
    subscribers = list_subscribers()
    result = send_issue_to_subscribers(issue, subscribers)
    if result["failed"] and not result["sent"] and subscribers:
        update_issue_status(issue_id, "approved", last_error="send_failed")
        return {"ok": False, "reason": "send_failed", "result": result, "issue": get_issue(issue_id)}
    update_issue_status(issue_id, "sent", sent_at=_now(), last_error=None)
    return {"ok": True, "result": result, "issue": get_issue(issue_id)}


def send_test_to_owner(*, now: datetime | None = None) -> dict[str, Any]:
    preview = preview_next_issue(now=now)
    owner = newsletter_owner_email()
    subject = f"Wydanie testowe: {preview['subject']}"
    result = send_owner_message(
        to=owner,
        subject=subject,
        html=preview["html"],
        text=preview["text"],
        issue_id=_ensure_preview_issue(preview),
        kind="test",
    )
    return {"ok": bool(result.get("sent") or result.get("skipped")), "result": result, "preview": preview}


def _ensure_preview_issue(preview: dict[str, Any]) -> int:
    existing = get_issue_by_week(preview["week_key"] + "-test")
    if existing:
        return int(existing["id"])
    issue = save_issue(
        week_key=preview["week_key"] + "-test",
        status="draft",
        subject=preview["subject"],
        html=preview["html"],
        text_body=preview["text"],
        content=_serialize_content(preview["content"]),
        approval_required=True,
        expires_at=_now() + DRAFT_TTL,
    )
    return int(issue["id"])


def _send_owner_preview(issue: dict[str, Any]) -> None:
    owner = newsletter_owner_email()
    subject, html, text = render_owner_preview(
        issue,
        approve_url(int(issue["id"])),
        reject_url(int(issue["id"])),
    )
    send_owner_message(
        to=owner,
        subject=subject,
        html=html,
        text=text,
        issue_id=int(issue["id"]),
        kind="owner_preview",
    )
    update_issue_status(int(issue["id"]), issue["status"], owner_preview_sent_at=_now())


def _build_content(now: datetime) -> dict[str, Any]:
    builder = _build_impl or build_issue_content
    return builder(now=now, seen_keys=seen_item_keys())


def _serialize_content(content: dict[str, Any]) -> dict[str, Any]:
    serialized = dict(content)
    sections = []
    for section in content.get("sections") or []:
        items = []
        for item in section.get("items") or []:
            row = dict(item)
            stamp = row.get("item_date")
            if hasattr(stamp, "isoformat"):
                row["item_date"] = stamp.isoformat()
            items.append(row)
        sections.append({**section, "items": items})
    serialized["sections"] = sections
    return serialized


def _is_monday_morning(local: datetime) -> bool:
    return local.weekday() == 0 and (local.hour > 7 or (local.hour == 7 and local.minute >= 0))


def _loop() -> None:
    while True:
        try:
            expire_stale_drafts(_now())
            local = _now().astimezone(_WARSAW)
            if _is_monday_morning(local):
                run_weekly_newsletter(now=_now())
            else:
                _retry_sending()
        except Exception:
            log.warning("Harmonogram newslettera nie zakończył przebiegu.")
        time.sleep(_LOOP_SECONDS)


def _retry_sending() -> None:
    try:
        from app.db import connect as db_connect, ensure_db

        ensure_db()
        with db_connect() as conn:
            rows = conn.execute(
                "SELECT id FROM newsletter_issues WHERE status IN ('approved', 'sending')"
            ).fetchall()
        for row in rows:
            send_approved_issue(int(row["id"]))
    except Exception:
        log.warning("Ponowienie wysyłki newslettera nie powiodło się.")
