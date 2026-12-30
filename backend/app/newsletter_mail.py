"""Szablon HTML i tekstowy newslettera oraz wysyłka."""

from __future__ import annotations

import logging
import time
from datetime import date, datetime
from html import escape
from typing import Any

from app.config import legal_settings, public_base_url
from app.email_service import send_email, send_email_batch
from app.newsletter import list_unsubscribe_headers, unsubscribe_url
from app.newsletter_store import mark_delivery, pending_deliveries, reserve_delivery

log = logging.getLogger(__name__)

BATCH_SIZE = 40
BATCH_PAUSE_S = 0.6
MAX_ATTEMPTS = 3


def render_issue_html(content: dict[str, Any], *, unsubscribe: str, panel_url: str) -> str:
    base = public_base_url()
    legal = legal_settings()
    sections_html = []
    for section in content.get("sections") or []:
        items_html = []
        for item in section.get("items") or []:
            date_label = _date_label(item.get("item_date"))
            source = escape(item.get("source_url") or "")
            items_html.append(
                f"""
                <tr>
                  <td style="padding:0 0 16px">
                    <p style="margin:0 0 4px;font-size:16px;font-weight:700;color:#101820">{escape(item.get("title") or "")}</p>
                    <p style="margin:0 0 6px;font-size:14px;line-height:1.5;color:#344054">{escape(item.get("summary") or "")}</p>
                    <p style="margin:0;font-size:13px;color:#667085">{escape(date_label)}
                    {" · " if date_label else ""}
                    <a href="{source}" style="color:#0D5C5C">{escape(item.get("source_name") or "Źródło")}</a></p>
                  </td>
                </tr>
                """
            )
        sections_html.append(
            f"""
            <tr>
              <td style="padding:18px 0 8px">
                <h2 style="margin:0;font-size:18px;color:#0D5C5C">{escape(section.get("title") or "")}</h2>
              </td>
            </tr>
            {''.join(items_html)}
            """
        )
    body = "".join(sections_html) or "<tr><td><p>W tym tygodniu nie zebrano nowych pozycji ze źródeł.</p></td></tr>"
    return f"""<!DOCTYPE html>
<html lang="pl">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{escape(content.get("subject") or "Newsletter")}</title>
</head>
<body style="margin:0;padding:0;background:#f6f8f8;font-family:Inter,Segoe UI,sans-serif;color:#101820">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f6f8f8">
    <tr>
      <td align="center" style="padding:20px 12px">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:640px;background:#ffffff;border:1px solid #e6e9ee;border-radius:16px">
          <tr>
            <td style="padding:22px 22px 8px">
              <p style="margin:0;color:#0D5C5C;font-weight:800;font-size:20px">Ar — Radar gruntów</p>
              <h1 style="margin:10px 0 0;font-size:22px;line-height:1.3">Cotygodniowy newsletter o gruntach</h1>
              <p style="margin:8px 0 0;color:#667085;font-size:14px">Wydanie {escape(content.get("week_key") or "")}. Informacje pochodzą z podlinkowanych źródeł publicznych.</p>
            </td>
          </tr>
          <tr>
            <td style="padding:8px 22px 12px">
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0">
                {body}
              </table>
            </td>
          </tr>
          <tr>
            <td style="padding:16px 22px 22px;border-top:1px solid #e6e9ee;color:#667085;font-size:13px;line-height:1.5">
              <p style="margin:0 0 8px">Newsletter jest bezpłatny. Wypisanie nie wpływa na konto w serwisie.</p>
              <p style="margin:0 0 8px">
                <a href="{escape(unsubscribe)}" style="color:#0D5C5C">Wypisz się z newslettera</a>
                ·
                <a href="{escape(panel_url)}" style="color:#0D5C5C">Panel konta</a>
                ·
                <a href="{escape(base)}/kontakt" style="color:#0D5C5C">Dane firmy i kontakt</a>
                ·
                <a href="{escape(base)}/newsletter" style="color:#0D5C5C">Archiwum wydań</a>
              </p>
              <p style="margin:0">{escape(legal.get("company_name") or "")}, {escape(legal.get("address") or "")}</p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>
"""


def render_issue_text(content: dict[str, Any], *, unsubscribe: str, panel_url: str) -> str:
    base = public_base_url()
    lines = [
        "Ar — Radar gruntów",
        "Cotygodniowy newsletter o gruntach",
        f"Wydanie {content.get('week_key') or ''}",
        "",
    ]
    for section in content.get("sections") or []:
        lines.append(section.get("title") or "")
        lines.append("")
        for item in section.get("items") or []:
            lines.append(item.get("title") or "")
            if item.get("summary"):
                lines.append(item["summary"])
            date_label = _date_label(item.get("item_date"))
            if date_label:
                lines.append(date_label)
            if item.get("source_url"):
                lines.append(f"Źródło: {item['source_url']}")
            lines.append("")
    if not content.get("sections"):
        lines.append("W tym tygodniu nie zebrano nowych pozycji ze źródeł.")
        lines.append("")
    lines.extend(
        [
            "Newsletter jest bezpłatny. Wypisanie nie wpływa na konto w serwisie.",
            f"Wypisz się: {unsubscribe}",
            f"Panel konta: {panel_url}",
            f"Dane firmy i kontakt: {base}/kontakt",
            f"Archiwum: {base}/newsletter",
        ]
    )
    return "\n".join(lines)


def render_owner_preview(issue: dict[str, Any], approve: str, reject: str) -> tuple[str, str, str]:
    subject = f"Do zatwierdzenia: {issue.get('subject') or 'newsletter'}"
    preview_html = issue.get("html") or ""
    html = f"""
    <div style="font-family:Inter,Segoe UI,sans-serif;color:#101820;line-height:1.5">
      <p style="color:#0D5C5C;font-weight:700">Ar — Radar gruntów</p>
      <h1 style="font-size:20px">Podgląd wydania newslettera</h1>
      <p>Pierwsze wydania wymagają zatwierdzenia przed wysyłką do osób zapisanych. Linki są ważne do wygaśnięcia szkicu.</p>
      <p>
        <a href="{escape(approve)}" style="color:#0D5C5C;font-weight:700">Zatwierdź i wyślij</a>
        ·
        <a href="{escape(reject)}" style="color:#0D5C5C">Odrzuć</a>
      </p>
      <hr />
      {preview_html}
    </div>
    """
    text = (
        "Podgląd wydania newslettera.\n\n"
        f"Zatwierdź i wyślij: {approve}\n"
        f"Odrzuć: {reject}\n\n"
        f"{issue.get('text_body') or ''}"
    )
    return subject, html, text


def send_issue_to_subscribers(issue: dict[str, Any], subscribers: list[dict[str, Any]]) -> dict[str, int]:
    sent = 0
    failed = 0
    skipped = 0
    for subscriber in subscribers:
        reserve_delivery(
            issue_id=int(issue["id"]),
            email=subscriber["email"],
            kind="subscriber",
            user_id=int(subscriber["id"]),
        )
    pending = pending_deliveries(int(issue["id"]), "subscriber")
    batch: list[dict[str, Any]] = []
    batch_rows: list[dict[str, Any]] = []

    def flush() -> None:
        nonlocal sent, failed, skipped, batch, batch_rows
        if not batch:
            return
        result = send_email_batch(batch)
        if result.get("skipped"):
            for row in batch_rows:
                mark_delivery(int(row["id"]), status="failed", error="missing_api_key")
                skipped += 1
        elif result.get("ok"):
            ids = result.get("ids") or []
            for index, row in enumerate(batch_rows):
                provider_id = ids[index] if index < len(ids) else None
                mark_delivery(int(row["id"]), status="sent", provider_id=provider_id)
                sent += 1
        else:
            for row in batch_rows:
                mark_delivery(int(row["id"]), status="failed", error=result.get("reason") or "provider_error")
                failed += 1
        batch = []
        batch_rows = []
        time.sleep(BATCH_PAUSE_S)

    users_by_email = {item["email"].strip().lower(): item for item in subscribers}
    for row in pending:
        if int(row.get("attempts") or 0) >= MAX_ATTEMPTS and row.get("status") == "failed":
            failed += 1
            continue
        if row.get("status") == "sent":
            skipped += 1
            continue
        email = row["email"]
        user = users_by_email.get(email) or {"id": row.get("user_id"), "email": email}
        user_id = int(user["id"]) if user.get("id") else 0
        unsub = unsubscribe_url(user_id, email) if user_id else f"{public_base_url()}/newsletter"
        html = render_issue_html(
            issue.get("content") or {},
            unsubscribe=unsub,
            panel_url=f"{public_base_url()}/",
        )
        text = render_issue_text(
            issue.get("content") or {},
            unsubscribe=unsub,
            panel_url=f"{public_base_url()}/",
        )
        headers = list_unsubscribe_headers(user_id, email) if user_id else None
        batch.append(
            {
                "to": email,
                "subject": issue.get("subject") or "Newsletter",
                "html": html,
                "text": text,
                "headers": headers,
            }
        )
        batch_rows.append(row)
        if len(batch) >= BATCH_SIZE:
            flush()
    flush()
    return {"sent": sent, "failed": failed, "skipped": skipped}


def send_owner_message(*, to: str, subject: str, html: str, text: str, issue_id: int, kind: str) -> dict[str, Any]:
    delivery = reserve_delivery(issue_id=issue_id, email=to, kind=kind)
    if delivery.get("status") == "sent":
        return {"ok": True, "sent": True, "skipped": True, "reason": "already_sent"}
    result = send_email(to=to, subject=subject, html=html, text=text)
    if result.get("sent"):
        mark_delivery(int(delivery["id"]), status="sent", provider_id=result.get("id"))
    elif result.get("skipped"):
        mark_delivery(int(delivery["id"]), status="failed", error="missing_api_key")
    else:
        mark_delivery(int(delivery["id"]), status="failed", error=result.get("reason") or "provider_error")
    return result


def _date_label(value) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    text = str(value)
    if len(text) >= 10 and text[4] == "-":
        try:
            parsed = date.fromisoformat(text[:10])
            return parsed.strftime("%d.%m.%Y")
        except ValueError:
            return text
    return text
