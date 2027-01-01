from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image

from app.main import app
from app.seo import (
    canonical_redirect_url,
    normalize_host,
    request_host,
    should_redirect_to_canonical,
)

SEO_TITLE = "Radar Gruntów: analiza działek, MPZP i RCN"
SEO_DESCRIPTION = (
    "Analiza działek z mapą, planami i cenami. MPZP, plan ogólny gminy, ceny RCN, uzbrojenie GESUT, "
    "podział gruntów i alerty. Publiczne dane GUGiK, ISOK i usług gminnych."
)


def test_homepage_exposes_seo_and_social_preview_tags():
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    assert '<html lang="pl">' in html
    assert f"<title>{SEO_TITLE}</title>" in html
    assert f'<meta name="description" content="{SEO_DESCRIPTION}" />' in html
    assert '<link rel="canonical" href="https://radargruntow.pl/" />' in html
    assert 'rel="icon"' in html
    assert 'href="/static/ar-logo.svg?v=' in html
    assert 'property="og:type" content="website"' in html
    assert 'property="og:locale" content="pl_PL"' in html
    assert 'property="og:site_name" content="Radar Gruntów"' in html
    assert "<h1>Radar Gruntów</h1>" in html
    assert "Analiza działek z mapą, planami i cenami" in html
    assert 'rel="manifest"' in html
    assert "application/ld+json" in html
    assert '"@type":"Organization"' in html or '"@type": "Organization"' in html
    assert "FAQPage" in html
    assert "SearchAction" in html
    assert f'property="og:title" content="{SEO_TITLE}"' in html
    assert f'property="og:description" content="{SEO_DESCRIPTION}"' in html
    assert 'property="og:url" content="https://radargruntow.pl/"' in html
    assert 'property="og:image" content="https://radargruntow.pl/static/og-image.png"' in html
    assert 'property="og:image:width" content="1200"' in html
    assert 'property="og:image:height" content="630"' in html
    assert 'name="twitter:card" content="summary_large_image"' in html
    assert f'name="twitter:title" content="{SEO_TITLE}"' in html
    assert f'name="twitter:description" content="{SEO_DESCRIPTION}"' in html
    assert 'name="twitter:image" content="https://radargruntow.pl/static/og-image.png"' in html
    lowered = html.lower()
    assert "pokazujemy" not in lowered
    assert "pomagamy" not in lowered


def test_favicon_and_og_image_are_served():
    client = TestClient(app)
    logo = client.get("/static/ar-logo.svg")
    assert logo.status_code == 200
    assert "svg" in logo.headers.get("content-type", "")
    assert "#0D5C5C" in logo.text
    assert "M17 37.5A9.5 9.5 0 0 1 26.5 47" in logo.text
    assert "Znak Radar Gruntów" in logo.text
    assert "#2EE6B8" not in logo.text
    assert "28.8 17.8" not in logo.text

    image = client.get("/static/og-image.png")
    assert image.status_code == 200
    assert image.headers.get("content-type", "").startswith("image/png")
    with Image.open(BytesIO(image.content)) as png:
        assert png.format == "PNG"
        assert png.size == (1200, 630)


def test_robots_txt_allows_indexing_and_points_to_sitemap():
    client = TestClient(app)
    response = client.get("/robots.txt")
    assert response.status_code == 200
    assert response.headers.get("content-type", "").startswith("text/plain")
    body = response.text
    assert "User-agent: *" in body
    assert "Allow: /" in body
    assert "Disallow: /api/" in body
    assert "Disallow: /newsletter/admin" in body
    assert "User-agent: GPTBot" in body
    assert "User-agent: OAI-SearchBot" in body
    assert "User-agent: ClaudeBot" in body
    assert "User-agent: PerplexityBot" in body
    assert "User-agent: Google-Extended" in body
    assert "Sitemap: https://radargruntow.pl/sitemap.xml" in body


def test_sitemap_xml_lists_canonical_homepage():
    client = TestClient(app)
    response = client.get("/sitemap.xml")
    assert response.status_code == 200
    assert "xml" in response.headers.get("content-type", "")
    body = response.text
    assert "<loc>https://radargruntow.pl/</loc>" in body
    assert "<loc>https://radargruntow.pl/regulamin</loc>" in body
    assert "<loc>https://radargruntow.pl/polityka-prywatnosci</loc>" in body
    assert "<loc>https://radargruntow.pl/kontakt</loc>" in body
    assert "<loc>https://radargruntow.pl/newsletter</loc>" in body
    assert "<loc>https://radargruntow.pl/jak-to-dziala</loc>" in body
    assert "<loc>https://radargruntow.pl/faq</loc>" in body
    assert "<loc>https://radargruntow.pl/cennik</loc>" in body
    assert "<loc>https://radargruntow.pl/przykladowy-raport</loc>" in body
    assert "<loc>https://radargruntow.pl/static/przyklad/Raport-Radar-Gruntow-Zakrzewska-Wola-26.pdf</loc>" in body
    assert "<lastmod>" in body
    assert "http://www.sitemaps.org/schemas/sitemap/0.9" in body
    assert response.headers.get("content-type", "").startswith("application/xml; charset=utf-8")
    assert "<lastmod>" in body
    assert body.count("<lastmod>") == body.count("<loc>")


def test_alias_hosts_redirect_permanently_and_keep_path_and_query():
    client = TestClient(app)
    for host in ("radar-gruntow.pl", "www.radar-gruntow.pl", "www.radargruntow.pl"):
        response = client.get(
            "/static/app.css?v=1&x=2",
            headers={"Host": host},
            follow_redirects=False,
        )
        assert response.status_code == 301, host
        assert response.headers["location"] == "https://radargruntow.pl/static/app.css?v=1&x=2"


def test_forwarded_host_header_triggers_canonical_redirect():
    client = TestClient(app)
    response = client.get(
        "/?dzialka=140605_5.0041.26",
        headers={"Host": "radargruntow.pl", "X-Forwarded-Host": "www.radar-gruntow.pl"},
        follow_redirects=False,
    )
    assert response.status_code == 301
    assert response.headers["location"] == "https://radargruntow.pl/?dzialka=140605_5.0041.26"


def test_health_localhost_and_temporary_hosts_are_not_redirected():
    client = TestClient(app)
    health = client.get(
        "/api/health",
        headers={"Host": "radar-gruntow.pl"},
        follow_redirects=False,
    )
    assert health.status_code != 301

    for host in (
        "localhost",
        "localhost:8000",
        "127.0.0.1",
        "127.0.0.1:8000",
        "radar-gruntow.onrender.com",
        "radargruntow.pl",
        "testserver",
    ):
        response = client.get("/", headers={"Host": host}, follow_redirects=False)
        assert response.status_code == 200, host
        assert "Radar Gruntów" in response.text


def test_host_normalization_and_redirect_decision():
    assert normalize_host("WWW.Radar-Gruntow.PL:443") == "www.radar-gruntow.pl"
    assert normalize_host("radar-gruntow.pl, proxy.internal") == "radar-gruntow.pl"
    assert request_host({"x-forwarded-host": "www.radargruntow.pl", "host": "radargruntow.pl"}) == (
        "www.radargruntow.pl"
    )
    assert should_redirect_to_canonical("radar-gruntow.pl", "/")
    assert should_redirect_to_canonical("www.radargruntow.pl", "/sitemap.xml")
    assert not should_redirect_to_canonical("radar-gruntow.pl", "/api/health")
    assert not should_redirect_to_canonical("localhost", "/")
    assert not should_redirect_to_canonical("127.0.0.1", "/")
    assert not should_redirect_to_canonical("radar-gruntow.onrender.com", "/")
    assert not should_redirect_to_canonical("radargruntow.pl", "/")
    assert canonical_redirect_url("/mapa", "q=1") == "https://radargruntow.pl/mapa?q=1"


def test_public_content_pages_have_unique_titles_and_one_h1():
    client = TestClient(app)
    pages = {
        "/": SEO_TITLE,
        "/jak-to-dziala": "Jak to działa — Radar Gruntów",
        "/faq": "Pytania i odpowiedzi — Radar Gruntów",
        "/cennik": "Cennik planów i raportu PDF — Radar Gruntów",
        "/przykladowy-raport": "Przykładowy raport PDF działki — Radar Gruntów",
        "/kontakt": "Dane firmy i kontakt — Radar Gruntów",
        "/regulamin": "Regulamin — Radar Gruntów",
        "/polityka-prywatnosci": "Polityka prywatności i cookies — Radar Gruntów",
        "/newsletter": "Newsletter o gruntach — Radar Gruntów",
    }
    seen_titles = set()
    seen_descriptions = set()
    for path, title in pages.items():
        response = client.get(path)
        assert response.status_code == 200, path
        html = response.text
        assert f"<title>{title}</title>" in html, path
        assert html.count("<h1") == 1, path
        assert 'lang="pl"' in html
        assert 'rel="canonical"' in html
        assert 'property="og:image"' in html
        assert "Radar Gruntów" in html
        assert "Ar — Radar gruntów" not in html
        seen_titles.add(title)
        start = html.find('name="description" content="')
        assert start != -1, path
        description = html[start:].split('"', 3)[3]
        seen_descriptions.add(description)
        lowered = html.lower()
        assert "pokazujemy" not in lowered
        assert "pomagamy" not in lowered
    assert len(seen_titles) == len(pages)
    assert len(seen_descriptions) == len(pages)


def test_faq_llms_manifest_and_icons_are_public():
    client = TestClient(app)
    faq = client.get("/faq")
    assert "Jak sprawdzić przeznaczenie działki?" in faq.text
    assert "Czym różni się MPZP od planu ogólnego?" in faq.text
    assert "Co to jest RCN?" in faq.text
    assert "FAQPage" in faq.text

    pricing = client.get("/cennik")
    assert "Zobacz przykładowy raport" in pricing.text
    report = client.get("/przykladowy-raport")
    assert "Pobierz przykładowy raport PDF" in report.text
    assert "Sprawdź swoją działkę" in report.text
    assert "1 stycznia 2027" in report.text
    assert "39 zł brutto" in report.text
    assert "Raport-Radar-Gruntow-Zakrzewska-Wola-26.pdf" in report.text
    pdf = client.get("/static/przyklad/Raport-Radar-Gruntow-Zakrzewska-Wola-26.pdf")
    assert pdf.status_code == 200
    assert pdf.headers.get("content-type", "").startswith("application/pdf")
    assert pdf.content.startswith(b"%PDF")

    llms = client.get("/llms.txt")
    assert llms.status_code == 200
    assert llms.text.startswith("# Radar Gruntów")
    assert "https://radargruntow.pl/faq" in llms.text
    full = client.get("/llms-full.txt")
    assert full.status_code == 200
    assert "Radaru Gruntów" in full.text or "Radarze Gruntów" in full.text or "Radar Gruntów" in full.text

    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    payload = manifest.json()
    assert payload["name"] == "Radar Gruntów"
    assert payload["short_name"] == "Radar Gruntów"
    assert payload["lang"] == "pl"
    assert payload["start_url"] == "/?source=pwa"
    assert payload["scope"] == "/"
    assert payload["display"] == "standalone"
    purposes = {(icon["sizes"], icon.get("purpose")) for icon in payload["icons"]}
    assert ("192x192", "any") in purposes
    assert ("512x512", "any") in purposes
    assert ("192x192", "maskable") in purposes
    assert ("512x512", "maskable") in purposes
    factors = {shot["form_factor"] for shot in payload["screenshots"]}
    assert factors == {"narrow", "wide"}
    assert any(item["name"] == "Mapa" for item in payload["shortcuts"])
    assert any(item["name"] == "Panel" for item in payload["shortcuts"])

    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert sw.headers.get("content-type", "").startswith("text/javascript")
    assert sw.headers.get("cache-control") == "no-cache"
    assert "radar-pwa-" in sw.text
    assert "__ASSET_VERSION__" not in sw.text
    assert "?v=" in sw.text
    assert "/api/" in sw.text
    offline = client.get("/offline.html")
    assert offline.status_code == 200
    assert "Brak połączenia z internetem" in offline.text
    assert "Mapa i analizy wymagają sieci" in offline.text

    home = client.get("/").text
    assert 'rel="manifest"' in home
    assert "apple-mobile-web-app-capable" in home
    assert "Zainstaluj aplikację" in home
    assert "Ikona na ekranie, pełny ekran, bez instalowania ze sklepu" in home
    assert "data-pwa-new" in home
    assert "pwa-install-cta" in home
    assert "/static/pwa.js?v=" in home
    assert "/static/app.css?v=" in home
    assert home.count("pwa-install-cta-header") == 1
    assert client.get("/").headers.get("cache-control") == "no-cache"
    assert "/static/pages.css?v=" in client.get("/faq").text
    pwa_js = client.get("/static/pwa.js").text
    assert "beforeinstallprompt" in pwa_js
    assert "Udostępnij" in client.get("/").text
    assert "Instalacja zależy od przeglądarki" in home
    assert "Jak zainstalować aplikację?" in client.get("/faq").text

    icon = client.get("/favicon.ico")
    assert icon.status_code == 200
    apple = client.get("/static/apple-touch-icon.png")
    assert apple.status_code == 200
    with Image.open(BytesIO(apple.content)) as png:
        assert png.size == (180, 180)


def test_site_verification_meta_tags_render_only_when_env_vars_are_set(monkeypatch):
    client = TestClient(app)
    monkeypatch.delenv("GOOGLE_SITE_VERIFICATION", raising=False)
    monkeypatch.delenv("BING_SITE_VERIFICATION", raising=False)
    bare = client.get("/").text
    assert "google-site-verification" not in bare
    assert "msvalidate.01" not in bare
    assert "{{SITE_VERIFICATION}}" not in bare

    monkeypatch.setenv("GOOGLE_SITE_VERIFICATION", 'google-token"><script>')
    monkeypatch.setenv("BING_SITE_VERIFICATION", "bing-token&x")
    for path in ("/", "/faq", "/kontakt", "/newsletter"):
        html = client.get(path).text
        assert (
            '<meta name="google-site-verification" content="google-token&quot;&gt;&lt;script&gt;" />'
            in html
        ), path
        assert '<meta name="msvalidate.01" content="bing-token&amp;x" />' in html, path
        assert "<script>" not in html.split("google-site-verification", 1)[1][:80]

    monkeypatch.delenv("BING_SITE_VERIFICATION", raising=False)
    google_only = client.get("/cennik").text
    assert 'name="google-site-verification"' in google_only
    assert "msvalidate.01" not in google_only


def test_head_requests_return_get_headers_without_body():
    client = TestClient(app)
    paths = (
        "/",
        "/faq",
        "/jak-to-dziala",
        "/cennik",
        "/przykladowy-raport",
        "/kontakt",
        "/regulamin",
        "/polityka-prywatnosci",
        "/newsletter",
        "/sitemap.xml",
        "/robots.txt",
        "/llms.txt",
        "/llms-full.txt",
    )
    for path in paths:
        headers = {"Accept-Encoding": "identity"}
        get_response = client.get(path, headers=headers)
        head_response = client.head(path, headers=headers)
        assert get_response.status_code == 200, path
        assert head_response.status_code == 200, path
        assert head_response.content == b"", path
        assert head_response.headers.get("content-type") == get_response.headers.get("content-type"), path
        assert head_response.headers.get("content-length") == get_response.headers.get("content-length"), path
        assert head_response.headers.get("content-length") == str(len(get_response.content)), path
    sitemap = client.head("/sitemap.xml")
    assert sitemap.headers.get("content-type", "").startswith("application/xml; charset=utf-8")
    assert sitemap.headers.get("content-length") not in {None, "0"}


def test_sitemap_lastmod_uses_iso_date_and_newsletter_sent_date(monkeypatch):
    from app import seo

    xml = seo.sitemap_xml(
        ["/newsletter/2026-W01"],
        lastmod="2026-12-31",
        issue_lastmods={"/newsletter/2026-W01": "2026-01-05T07:00:00+00:00"},
    )
    assert "<loc>https://radargruntow.pl/</loc>\n    <lastmod>2026-12-31</lastmod>" in xml
    assert "<loc>https://radargruntow.pl/newsletter/2026-W01</loc>\n    <lastmod>2026-01-05</lastmod>" in xml
    assert seo.iso_date("2026-03-09T12:00:00") == "2026-03-09"


def test_static_assets_get_cache_headers_and_html_stays_gzip_capable():
    client = TestClient(app)
    css = client.get("/static/app.css")
    assert css.status_code == 200
    assert css.headers.get("cache-control") == "no-cache"
    versioned = client.get("/static/app.css?v=test")
    assert "immutable" in versioned.headers.get("cache-control", "")
    home = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert home.status_code == 200
    assert "Radar Gruntów" in home.text
