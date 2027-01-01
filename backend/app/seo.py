"""SEO i AEO: kanoniczna domena, robots, sitemap, metadane, JSON-LD i llms.txt."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from html import escape
from typing import Any
from urllib.parse import urlunsplit

from app.brand import SITE_NAME, SITE_ORIGIN, SITE_TAGLINE
from app.config import STATIC_DIR, legal_settings

CANONICAL_ORIGIN = SITE_ORIGIN
CANONICAL_HOST = "radargruntow.pl"
HEALTH_PATH = "/api/health"

REDIRECT_HOSTS = frozenset(
    {
        "radar-gruntow.pl",
        "www.radar-gruntow.pl",
        "www.radargruntow.pl",
    }
)

PASSTHROUGH_HOSTS = frozenset(
    {
        "localhost",
        "127.0.0.1",
        "::1",
        "radar-gruntow.onrender.com",
        CANONICAL_HOST,
        "testserver",
    }
)

DISALLOW_PATHS = (
    "/api/",
    "/newsletter/admin",
    "/newsletter/zatwierdz",
    "/newsletter/odrzuc",
    "/newsletter/wypisz",
    "/admin",
    "/panel",
)

AI_AND_SEARCH_AGENTS = (
    "Googlebot",
    "Bingbot",
    "GPTBot",
    "OAI-SearchBot",
    "ChatGPT-User",
    "ClaudeBot",
    "Claude-SearchBot",
    "Claude-User",
    "PerplexityBot",
    "Perplexity-User",
    "Google-Extended",
    "Applebot",
    "Applebot-Extended",
)

STATIC_SITEMAP_PATHS = (
    "/",
    "/jak-to-dziala",
    "/faq",
    "/cennik",
    "/przykladowy-raport",
    "/static/przyklad/Raport-Radar-Gruntow-Zakrzewska-Wola-26.pdf",
    "/newsletter",
    "/kontakt",
    "/regulamin",
    "/polityka-prywatnosci",
)

HOME_TITLE = f"{SITE_NAME}: analiza działek, MPZP i RCN"
HOME_DESCRIPTION = (
    f"{SITE_TAGLINE}. MPZP, plan ogólny gminy, ceny RCN, uzbrojenie GESUT, "
    "podział gruntów i alerty. Publiczne dane GUGiK, ISOK i usług gminnych."
)

PAGE_META: dict[str, dict[str, str]] = {
    "/": {
        "title": HOME_TITLE,
        "description": HOME_DESCRIPTION,
    },
    "/jak-to-dziala": {
        "title": f"Jak to działa — {SITE_NAME}",
        "description": (
            "Jak sprawdza się działkę w Radarze Gruntów: numer TERYT albo klik na mapie, "
            "MPZP, plan ogólny, RCN, uzbrojenie i raport PDF."
        ),
    },
    "/faq": {
        "title": f"Pytania i odpowiedzi — {SITE_NAME}",
        "description": (
            "Jak sprawdzić przeznaczenie działki, czym różni się MPZP od planu ogólnego, "
            "co to jest RCN, jak wycenić działkę i co zawiera raport PDF."
        ),
    },
    "/cennik": {
        "title": f"Cennik planów i raportu PDF — {SITE_NAME}",
        "description": (
            "Ceny brutto: Darmowy 0 zł, Start 49 zł, Inwestor 99 zł, Pro 199 zł, "
            "raport PDF działki 39 zł. Płatność nie odnawia się automatycznie."
        ),
    },
    "/przykladowy-raport": {
        "title": f"Przykładowy raport PDF działki — {SITE_NAME}",
        "description": (
            "Co zawiera raport PDF działki: tożsamość, mapa, MPZP, plan ogólny, RCN, "
            "Bezpłatny przykładowy raport PDF działki Zakrzewska Wola 26 z 1 stycznia 2027 r.: mapa, MPZP, RCN, GESUT i okolica."
        ),
    },
    "/newsletter": {
        "title": f"Newsletter o gruntach — {SITE_NAME}",
        "description": (
            "Bezpłatny cotygodniowy newsletter o gruntach, przepisach i inwestycjach. "
            "Archiwum wysłanych wydań jest publiczne."
        ),
    },
    "/kontakt": {
        "title": f"Dane firmy i kontakt — {SITE_NAME}",
        "description": (
            f"Dane usługodawcy serwisu {SITE_NAME}: nazwa, NIP, adres, e-mail i telefon."
        ),
    },
    "/regulamin": {
        "title": f"Regulamin — {SITE_NAME}",
        "description": (
            f"Regulamin świadczenia usług drogą elektroniczną w serwisie {SITE_NAME}."
        ),
    },
    "/polityka-prywatnosci": {
        "title": f"Polityka prywatności i cookies — {SITE_NAME}",
        "description": (
            f"Polityka prywatności i plików cookies serwisu {SITE_NAME}, w tym zasady RODO."
        ),
    },
}


def normalize_host(value: str | None) -> str:
    if not value:
        return ""
    host = value.split(",")[0].strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        if end != -1:
            return host[1:end]
        return host.strip("[]")
    if host.count(":") == 1:
        host = host.rsplit(":", 1)[0]
    return host.rstrip(".")


def request_host(headers) -> str:
    forwarded = headers.get("x-forwarded-host")
    host = headers.get("host")
    return normalize_host(forwarded or host)


def should_redirect_to_canonical(host: str, path: str) -> bool:
    cleaned_path = path or "/"
    if cleaned_path == HEALTH_PATH or cleaned_path.startswith(HEALTH_PATH + "/"):
        return False
    if not host or host in PASSTHROUGH_HOSTS:
        return False
    return host in REDIRECT_HOSTS


def canonical_redirect_url(path: str, query: str) -> str:
    target_path = path or "/"
    return urlunsplit(("https", CANONICAL_HOST, target_path, query, ""))


def canonical_url(path: str) -> str:
    cleaned = path or "/"
    if cleaned != "/" and cleaned.endswith("/"):
        cleaned = cleaned.rstrip("/")
    if cleaned == "/":
        return f"{CANONICAL_ORIGIN}/"
    return f"{CANONICAL_ORIGIN}{cleaned}"


def robots_txt() -> str:
    lines = ["User-agent: *", "Allow: /"]
    for path in DISALLOW_PATHS:
        lines.append(f"Disallow: {path}")
    lines.append("")
    for agent in AI_AND_SEARCH_AGENTS:
        lines.append(f"User-agent: {agent}")
        lines.append("Allow: /")
        for path in DISALLOW_PATHS:
            lines.append(f"Disallow: {path}")
        lines.append("")
    lines.append(f"Sitemap: {CANONICAL_ORIGIN}/sitemap.xml")
    lines.append("")
    return "\n".join(lines)


ROBOTS_TXT = robots_txt()


def iso_date(value: str | None = None) -> str:
    text = str(value or "").strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return datetime.now(timezone.utc).date().isoformat()


def sitemap_xml(
    issue_paths: list[str] | None = None,
    *,
    lastmod: str | None = None,
    issue_lastmods: dict[str, str] | None = None,
) -> str:
    default_lastmod = iso_date(lastmod)
    urls = list(STATIC_SITEMAP_PATHS)
    lastmods = {path: default_lastmod for path in urls}
    for path in issue_paths or []:
        if not path:
            continue
        if path not in urls:
            urls.append(path)
        lastmods[path] = iso_date((issue_lastmods or {}).get(path) or default_lastmod)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for path in urls:
        parts.append("  <url>")
        parts.append(f"    <loc>{canonical_url(path)}</loc>")
        parts.append(f"    <lastmod>{lastmods[path]}</lastmod>")
        parts.append("  </url>")
    parts.append("</urlset>")
    parts.append("")
    return "\n".join(parts)


SITEMAP_XML = sitemap_xml()


def _json_ld(data: Any) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f'<script type="application/ld+json">{payload}</script>'


def organization_node(legal: dict[str, str] | None = None) -> dict[str, Any]:
    legal = legal or legal_settings()
    node: dict[str, Any] = {
        "@type": "Organization",
        "@id": f"{CANONICAL_ORIGIN}/#organization",
        "name": legal.get("company_name") or SITE_NAME,
        "alternateName": SITE_NAME,
        "url": f"{CANONICAL_ORIGIN}/",
        "logo": f"{CANONICAL_ORIGIN}/static/icon-512.png",
        "email": legal.get("email") or "kontakt@radargruntow.pl",
        "telephone": legal.get("phone") or "",
        "address": {
            "@type": "PostalAddress",
            "streetAddress": legal.get("address") or "",
            "addressCountry": "PL",
        },
    }
    nip = (legal.get("nip") or "").strip()
    if nip and nip[0].isdigit():
        node["vatID"] = nip
        node["taxID"] = nip
    return node


def website_node() -> dict[str, Any]:
    return {
        "@type": "WebSite",
        "@id": f"{CANONICAL_ORIGIN}/#website",
        "name": SITE_NAME,
        "alternateName": ["radargruntow.pl", "Radar gruntów"],
        "url": f"{CANONICAL_ORIGIN}/",
        "inLanguage": "pl-PL",
        "publisher": {"@id": f"{CANONICAL_ORIGIN}/#organization"},
        "potentialAction": {
            "@type": "SearchAction",
            "target": f"{CANONICAL_ORIGIN}/?q={{search_term_string}}",
            "query-input": "required name=search_term_string",
        },
    }


def software_node() -> dict[str, Any]:
    return {
        "@type": ["SoftwareApplication", "WebApplication"],
        "@id": f"{CANONICAL_ORIGIN}/#app",
        "name": SITE_NAME,
        "url": f"{CANONICAL_ORIGIN}/",
        "applicationCategory": "BusinessApplication",
        "operatingSystem": "Web",
        "inLanguage": "pl-PL",
        "description": HOME_DESCRIPTION,
        "offers": [
            {
                "@type": "Offer",
                "name": "Darmowy",
                "price": "0",
                "priceCurrency": "PLN",
                "description": "Plan Darmowy, 0 zł brutto",
            },
            {
                "@type": "Offer",
                "name": "Start",
                "price": "49",
                "priceCurrency": "PLN",
                "description": "49 zł brutto za 30 dni albo 490 zł za rok",
            },
            {
                "@type": "Offer",
                "name": "Inwestor",
                "price": "99",
                "priceCurrency": "PLN",
                "description": "99 zł brutto za 30 dni albo 990 zł za rok",
            },
            {
                "@type": "Offer",
                "name": "Pro",
                "price": "199",
                "priceCurrency": "PLN",
                "description": "199 zł brutto za 30 dni albo 1990 zł za rok",
            },
            {
                "@type": "Offer",
                "name": "Raport PDF działki",
                "price": "39",
                "priceCurrency": "PLN",
                "description": "Raport PDF działki, 39 zł brutto jednorazowo",
            },
        ],
        "publisher": {"@id": f"{CANONICAL_ORIGIN}/#organization"},
    }


def breadcrumb_node(items: list[tuple[str, str]]) -> dict[str, Any]:
    elements = []
    for index, (name, path) in enumerate(items, start=1):
        elements.append(
            {
                "@type": "ListItem",
                "position": index,
                "name": name,
                "item": canonical_url(path),
            }
        )
    return {"@type": "BreadcrumbList", "itemListElement": elements}


def faq_node(pairs: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": question,
                "acceptedAnswer": {"@type": "Answer", "text": answer},
            }
            for question, answer in pairs
        ],
    }


def graph_json_ld(nodes: list[dict[str, Any]]) -> str:
    return _json_ld({"@context": "https://schema.org", "@graph": nodes})


def asset_version() -> str:
    digest = hashlib.sha256()
    for name in (
        "app.css",
        "app.js",
        "ai.js",
        "ai-markdown.js",
        "ai-voice.js",
        "pwa.js",
        "pages.css",
        "sw.js",
        "ar-logo.svg",
        "favicon.ico",
        "favicon-16.png",
        "favicon-32.png",
        "favicon-48.png",
        "apple-touch-icon.png",
        "icon-192.png",
        "icon-512.png",
        "icon-maskable-192.png",
        "icon-maskable-512.png",
        "og-image.png",
        "screenshot-wide.png",
        "screenshot-narrow.png",
    ):
        path = STATIC_DIR / name
        digest.update(path.read_bytes() if path.exists() else name.encode("utf-8"))
    return digest.hexdigest()[:12]


def apply_asset_version(html: str) -> str:
    version = asset_version()
    for path in (
        "/static/app.css",
        "/static/app.js",
        "/static/ai.js",
        "/static/ai-markdown.js",
        "/static/ai-voice.js",
        "/static/pwa.js",
        "/static/pages.css",
        "/static/ar-logo.svg",
        "/static/favicon-32.png",
        "/static/apple-touch-icon.png",
        "/favicon.ico",
    ):
        html = html.replace(f'"{path}"', f'"{path}?v={version}"')
        html = html.replace(f"'{path}'", f"'{path}?v={version}'")
    return html


def site_verification_tags() -> str:
    tags: list[str] = []
    google = (os.environ.get("GOOGLE_SITE_VERIFICATION") or "").strip()
    bing = (os.environ.get("BING_SITE_VERIFICATION") or "").strip()
    if google:
        tags.append(
            f'<meta name="google-site-verification" content="{escape(google, quote=True)}" />'
        )
    if bing:
        tags.append(f'<meta name="msvalidate.01" content="{escape(bing, quote=True)}" />')
    return "\n  ".join(tags)


def head_tags(
    *,
    title: str,
    description: str,
    path: str,
    robots: str = "index,follow",
    og_type: str = "website",
    json_ld: str = "",
    extra: str = "",
) -> str:
    url = canonical_url(path)
    image = f"{CANONICAL_ORIGIN}/static/og-image.png"
    safe_title = escape(title, quote=True)
    safe_description = escape(description, quote=True)
    return f"""  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <title>{escape(title)}</title>
  <meta name="description" content="{safe_description}" />
  <meta name="robots" content="{escape(robots, quote=True)}" />
  <link rel="canonical" href="{url}" />
  <link rel="describedby" href="{CANONICAL_ORIGIN}/llms.txt" />
  <meta name="theme-color" content="#0D5C5C" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="default" />
  <meta name="apple-mobile-web-app-title" content="Radar Gruntów" />
  <link rel="icon" href="/favicon.ico" sizes="any" />
  <link rel="icon" type="image/svg+xml" href="/static/ar-logo.svg" />
  <link rel="icon" type="image/png" sizes="32x32" href="/static/favicon-32.png" />
  <link rel="apple-touch-icon" href="/static/apple-touch-icon.png" />
  <link rel="manifest" href="/manifest.webmanifest" />
  <meta property="og:type" content="{escape(og_type, quote=True)}" />
  <meta property="og:locale" content="pl_PL" />
  <meta property="og:site_name" content="{escape(SITE_NAME, quote=True)}" />
  <meta property="og:title" content="{safe_title}" />
  <meta property="og:description" content="{safe_description}" />
  <meta property="og:url" content="{url}" />
  <meta property="og:image" content="{image}" />
  <meta property="og:image:width" content="1200" />
  <meta property="og:image:height" content="630" />
  <meta property="og:image:alt" content="{escape(SITE_NAME + ' — ' + SITE_TAGLINE, quote=True)}" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="{safe_title}" />
  <meta name="twitter:description" content="{safe_description}" />
  <meta name="twitter:image" content="{image}" />
  {site_verification_tags()}
  {json_ld}
  {extra}"""


def homepage_json_ld(faq_pairs: list[tuple[str, str]]) -> str:
    legal = legal_settings()
    return graph_json_ld(
        [
            organization_node(legal),
            website_node(),
            software_node(),
            faq_node(faq_pairs),
            breadcrumb_node([("Strona główna", "/")]),
        ]
    )


def page_json_ld(
    *,
    path: str,
    title: str,
    crumbs: list[tuple[str, str]],
    extra_nodes: list[dict[str, Any]] | None = None,
) -> str:
    nodes: list[dict[str, Any]] = [
        organization_node(),
        breadcrumb_node(crumbs),
        {
            "@type": "WebPage",
            "name": title,
            "url": canonical_url(path),
            "inLanguage": "pl-PL",
            "isPartOf": {"@id": f"{CANONICAL_ORIGIN}/#website"},
        },
    ]
    if extra_nodes:
        nodes.extend(extra_nodes)
    return graph_json_ld(nodes)


def llms_txt() -> str:
    return f"""# {SITE_NAME}

> {SITE_TAGLINE}. Serwis zestawia publiczne dane działki: MPZP, plan ogólny, RCN, uzbrojenie GESUT, ryzyka i orientacyjny podział. Zasięg funkcji regionalnych obejmuje województwo mazowieckie. Wyszukiwanie działki po numerze TERYT działa przez krajową usługę ULDK.

Base URL: {CANONICAL_ORIGIN}/

{SITE_NAME} nie zastępuje wypisu z MPZP, operatu szacunkowego ani warunków przyłączenia. Gdy źródło milczy, karta podaje brak danych.

Ceny brutto: Darmowy 0 zł; Start 49 zł / 30 dni albo 490 zł / rok; Inwestor 99 zł / 30 dni albo 990 zł / rok; Pro 199 zł / 30 dni albo 1990 zł / rok; raport PDF działki 39 zł.

Gdy funkcje AI są włączone, karta odpowiada na pytania tylko z danych działki, a opis zwykłym językiem ustawia filtry listy. Limit dzienny: niezalogowani 2, Darmowy 5, Start 30, Inwestor 100, Pro 300. Odpowiedź nie zastępuje dokumentów z gminy.

## Strony

- [Strona główna i mapa]({CANONICAL_ORIGIN}/): wyszukiwanie działki i mapa
- [Jak to działa]({CANONICAL_ORIGIN}/jak-to-dziala): przebieg analizy działki
- [Pytania i odpowiedzi]({CANONICAL_ORIGIN}/faq): MPZP, plan ogólny, RCN, wycena, GESUT, raport PDF
- [Cennik]({CANONICAL_ORIGIN}/cennik): plany i raport PDF
- [Przykładowy raport]({CANONICAL_ORIGIN}/przykladowy-raport): bezpłatny raport PDF działki Zakrzewska Wola 26
- [Plik przykładowego raportu]({CANONICAL_ORIGIN}/static/przyklad/Raport-Radar-Gruntow-Zakrzewska-Wola-26.pdf): PDF z 1 stycznia 2027 r.
- [Newsletter]({CANONICAL_ORIGIN}/newsletter): archiwum wydań
- [Kontakt]({CANONICAL_ORIGIN}/kontakt): dane usługodawcy
- [Pełny opis dla modeli]({CANONICAL_ORIGIN}/llms-full.txt): funkcje, ograniczenia i odpowiedzi FAQ

## Optional

- [Regulamin]({CANONICAL_ORIGIN}/regulamin)
- [Polityka prywatności]({CANONICAL_ORIGIN}/polityka-prywatnosci)
- [Mapa witryny]({CANONICAL_ORIGIN}/sitemap.xml)
"""


def llms_full_txt(faq_pairs: list[tuple[str, str]], how_it_works: str, report_scope: str) -> str:
    faq_blocks = []
    for question, answer in faq_pairs:
        faq_blocks.append(f"### {question}\n\n{answer}")
    faq_text = "\n\n".join(faq_blocks)
    return f"""# {SITE_NAME}

> {SITE_TAGLINE}.

Base URL: {CANONICAL_ORIGIN}/

## Czym jest serwis

{SITE_NAME} to aplikacja webowa do analizy działki dla inwestora gruntowego. Publiczne wyszukiwanie i mapa działają bez logowania. Konto nie jest wymagane do pierwszego sprawdzenia numeru TERYT albo kliknięcia działki na mapie.

## Jak to działa

{how_it_works}

## Cennik

- Darmowy — 0 zł: 5 analiz działek w miesiącu kalendarzowym, lista przetargów bez okazji, bez alertów. AI, gdy włączone: 5 pytań dziennie.
- Start — 49 zł / 30 dni albo 490 zł / rok: nielimitowane analizy, okazje, alerty w maksymalnie 2 gminach. AI, gdy włączone: 30 pytań dziennie.
- Inwestor — 99 zł / 30 dni albo 990 zł / rok: pełne alerty, nielimitowane gminy, adres do przekazywania maili. AI, gdy włączone: 100 pytań dziennie.
- Pro — 199 zł / 30 dni albo 1990 zł / rok: wszystko z Inwestora, raporty PDF bez limitu. AI, gdy włączone: 300 pytań dziennie.
- Raport PDF działki — 39 zł jednorazowo.

Płatność jest jednorazowa za okres i nie odnawia się automatycznie. Operatorem płatności jest Paynow.

## Raport PDF

{report_scope}

Bezpłatny przykładowy raport PDF działki Zakrzewska Wola 26 (TERYT 140605_5.0041.26) z 1 stycznia 2027 r. jest na stronie {CANONICAL_ORIGIN}/przykladowy-raport oraz w pliku {CANONICAL_ORIGIN}/static/przyklad/Raport-Radar-Gruntow-Zakrzewska-Wola-26.pdf. Raport dla własnej działki kosztuje 39 zł brutto albo jest bez limitu w planie Pro.

## Pytania i odpowiedzi

{faq_text}

## Adresy

- {CANONICAL_ORIGIN}/
- {CANONICAL_ORIGIN}/jak-to-dziala
- {CANONICAL_ORIGIN}/faq
- {CANONICAL_ORIGIN}/cennik
- {CANONICAL_ORIGIN}/przykladowy-raport
- {CANONICAL_ORIGIN}/static/przyklad/Raport-Radar-Gruntow-Zakrzewska-Wola-26.pdf
- {CANONICAL_ORIGIN}/newsletter
- {CANONICAL_ORIGIN}/kontakt
- {CANONICAL_ORIGIN}/llms.txt
"""


def manifest_json() -> dict[str, Any]:
    version = asset_version()
    return {
        "name": SITE_NAME,
        "short_name": SITE_NAME,
        "description": SITE_TAGLINE,
        "lang": "pl",
        "id": "/",
        "start_url": "/?source=pwa",
        "scope": "/",
        "display": "standalone",
        "background_color": "#f3f5f7",
        "theme_color": "#0D5C5C",
        "icons": [
            {"src": f"/static/icon-192.png?v={version}", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": f"/static/icon-512.png?v={version}", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": f"/static/icon-maskable-192.png?v={version}", "sizes": "192x192", "type": "image/png", "purpose": "maskable"},
            {"src": f"/static/icon-maskable-512.png?v={version}", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
        "screenshots": [
            {
                "src": "/static/screenshot-narrow.png",
                "sizes": "1080x1920",
                "type": "image/png",
                "form_factor": "narrow",
                "label": "Mapa działek w Radarze Gruntów",
            },
            {
                "src": "/static/screenshot-wide.png",
                "sizes": "1920x1080",
                "type": "image/png",
                "form_factor": "wide",
                "label": "Mapa działek w Radarze Gruntów",
            },
        ],
        "shortcuts": [
            {
                "name": "Mapa",
                "short_name": "Mapa",
                "url": "/?source=pwa",
                "icons": [{"src": f"/static/icon-192.png?v={version}", "sizes": "192x192", "type": "image/png"}],
            },
            {
                "name": "Panel",
                "short_name": "Panel",
                "url": "/?panel=konto",
                "icons": [{"src": f"/static/icon-192.png?v={version}", "sizes": "192x192", "type": "image/png"}],
            },
        ],
    }
