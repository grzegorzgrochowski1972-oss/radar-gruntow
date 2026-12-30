"""Publiczne strony archiwum, wypisu i zatwierdzenia newslettera."""

from __future__ import annotations

from html import escape

from app.config import legal_settings
from app.legal import _footer_html, _page
from app.newsletter_store import get_issue_by_week, list_sent_issues


def archive_html() -> str:
    legal = legal_settings()
    issues = []
    try:
        issues = list_sent_issues()
    except Exception:
        issues = []
    if not issues:
        body = "<p>Nie ma jeszcze wysłanych wydań newslettera.</p>"
    else:
        items = []
        for issue in issues:
            week = escape(issue.get("week_key") or "")
            subject = escape(issue.get("subject") or week)
            sent = escape(str(issue.get("sent_at") or "")[:10])
            items.append(
                f'<li><a href="/newsletter/{week}">{subject}</a>'
                f'{" — " + sent if sent else ""}</li>'
            )
        body = "<p>Archiwum wysłanych wydań bezpłatnego newslettera.</p><ul>" + "".join(items) + "</ul>"
    return _page(
        title="Newsletter — Ar — Radar gruntów",
        heading="Newsletter",
        body=body,
        legal=legal,
    )


def issue_html(week_key: str) -> str | None:
    issue = None
    try:
        issue = get_issue_by_week(week_key)
    except Exception:
        issue = None
    if not issue or issue.get("status") != "sent":
        return None
    legal = legal_settings()
    content = issue.get("content") or {}
    parts = [
        f"<p>Wydanie {escape(issue.get('week_key') or '')}. Informacje pochodzą z podlinkowanych źródeł publicznych.</p>"
    ]
    for section in content.get("sections") or []:
        parts.append(f"<h2>{escape(section.get('title') or '')}</h2>")
        parts.append("<ul>")
        for item in section.get("items") or []:
            title = escape(item.get("title") or "")
            summary = escape(item.get("summary") or "")
            source = escape(item.get("source_url") or "")
            date_label = escape(str(item.get("item_date") or ""))
            parts.append(
                "<li>"
                f"<strong>{title}</strong>"
                f"<p>{summary}</p>"
                f"<p>{date_label} "
                f'<a href="{source}">{escape(item.get("source_name") or "Źródło")}</a></p>'
                "</li>"
            )
        parts.append("</ul>")
    parts.append('<p><a href="/newsletter">Wróć do archiwum</a></p>')
    return _page(
        title=f"{issue.get('subject') or 'Newsletter'} — Ar — Radar gruntów",
        heading=issue.get("subject") or "Newsletter",
        body="".join(parts),
        legal=legal,
    )


def simple_notice_html(*, heading: str, message: str) -> str:
    legal = legal_settings()
    return _page(
        title=f"{heading} — Ar — Radar gruntów",
        heading=heading,
        body=f"<p>{escape(message)}</p><p><a href=\"/\">Wróć do serwisu</a></p>",
        legal=legal,
    )


def unsubscribe_confirm_html(token: str) -> str:
    legal = legal_settings()
    body = f"""
      <p>Wypisanie z newslettera nie usuwa konta w serwisie.</p>
      <form method="post" action="/newsletter/wypisz">
        <input type="hidden" name="token" value="{escape(token)}" />
        <button type="submit">Wypisz z newslettera</button>
      </form>
    """
    return _page(
        title="Wypisanie z newslettera — Ar — Radar gruntów",
        heading="Wypisanie z newslettera",
        body=body,
        legal=legal,
    )


def admin_html(*, preview: dict, owner_email: str) -> str:
    legal = legal_settings()
    sections = []
    content = preview.get("content") or {}
    for section in content.get("sections") or []:
        sections.append(f"<h2>{escape(section.get('title') or '')}</h2><ul>")
        for item in section.get("items") or []:
            sections.append(
                "<li>"
                f"<strong>{escape(item.get('title') or '')}</strong>"
                f"<p>{escape(item.get('summary') or '')}</p>"
                f"<p><a href=\"{escape(item.get('source_url') or '')}\">Źródło</a></p>"
                "</li>"
            )
        sections.append("</ul>")
    if not sections:
        sections.append("<p>W podglądzie nie ma pozycji. Źródła mogły nic nie oddać.</p>")
    approval = "tak" if preview.get("approval_required") else "nie"
    body = f"""
      <p>Podgląd następnego wydania. Konto właściciela: {escape(owner_email)}.</p>
      <p>Wysłane wydania: {int(preview.get("sent_issues") or 0)}. Wymagane zatwierdzenie: {approval}.</p>
      <p>
        <a href="/api/newsletter/admin/preview">Podgląd JSON</a>
      </p>
      <form method="post" action="/newsletter/admin/test-send">
        <button type="submit">Wyślij wydanie testowe do właściciela</button>
      </form>
      {''.join(sections)}
    """
    return _page(
        title="Podgląd newslettera — Ar — Radar gruntów",
        heading="Podgląd newslettera",
        body=body,
        legal=legal,
    )


# keep import used for type checkers / legal footer consistency
_ = _footer_html
