"""Publiczne strony archiwum, wypisu i zatwierdzenia newslettera."""

from __future__ import annotations

from html import escape

from app.brand import SITE_NAME
from app.config import legal_settings
from app.legal import _footer_html, _page
from app.newsletter_store import get_issue_by_week, list_sent_issues
from app.seo import PAGE_META, page_json_ld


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
    meta = PAGE_META["/newsletter"]
    return _page(
        title=meta["title"],
        heading="Newsletter",
        body=body,
        legal=legal,
        path="/newsletter",
        description=meta["description"],
        json_ld=page_json_ld(
            path="/newsletter",
            title=meta["title"],
            crumbs=[("Strona główna", "/"), ("Newsletter", "/newsletter")],
        ),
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
    subject = issue.get("subject") or "Newsletter"
    week = issue.get("week_key") or week_key
    path = f"/newsletter/{week}"
    title = f"{subject} — {SITE_NAME}"
    description = (
        f"Wydanie newslettera {SITE_NAME}: {subject}. "
        "Informacje pochodzą z podlinkowanych źródeł publicznych."
    )
    published = str(issue.get("sent_at") or "")[:10]
    article = {
        "@type": "Article",
        "headline": subject,
        "datePublished": published or None,
        "inLanguage": "pl-PL",
        "author": {"@type": "Organization", "name": SITE_NAME},
        "publisher": {"@type": "Organization", "name": SITE_NAME},
        "mainEntityOfPage": f"https://radargruntow.pl{path}",
    }
    article = {key: value for key, value in article.items() if value}
    return _page(
        title=title,
        heading=subject,
        body="".join(parts),
        legal=legal,
        path=path,
        description=description,
        og_type="article",
        json_ld=page_json_ld(
            path=path,
            title=title,
            crumbs=[
                ("Strona główna", "/"),
                ("Newsletter", "/newsletter"),
                (subject, path),
            ],
            extra_nodes=[article],
        ),
    )


def simple_notice_html(*, heading: str, message: str) -> str:
    legal = legal_settings()
    return _page(
        title=f"{heading} — {SITE_NAME}",
        heading=heading,
        body=f"<p>{escape(message)}</p><p><a href=\"/\">Wróć do serwisu</a></p>",
        legal=legal,
        path="/newsletter",
        description=heading,
        robots="noindex,nofollow",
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
        title=f"Wypisanie z newslettera — {SITE_NAME}",
        heading="Wypisanie z newslettera",
        body=body,
        legal=legal,
        path="/newsletter/wypisz",
        description="Wypisanie z bezpłatnego newslettera. Konto w serwisie zostaje bez zmian.",
        robots="noindex,nofollow",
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
        title=f"Podgląd newslettera — {SITE_NAME}",
        heading="Podgląd newslettera",
        body=body,
        legal=legal,
        path="/newsletter/admin",
        description="Podgląd wydania newslettera dla właściciela serwisu.",
        robots="noindex,nofollow",
    )


# keep import used for type checkers / legal footer consistency
_ = _footer_html
