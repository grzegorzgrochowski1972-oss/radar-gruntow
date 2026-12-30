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

SEO_TITLE = "Ar — Radar gruntów: analiza działek, MPZP i RCN"
SEO_DESCRIPTION = (
    "Analiza działek: MPZP, plan ogólny gminy, ceny RCN, podział gruntów i alerty na Telegramie. "
    "Publiczne dane GUGiK, ISOK i usług gminnych."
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
    assert 'href="/static/ar-logo.svg"' in html
    assert 'property="og:type" content="website"' in html
    assert 'property="og:locale" content="pl_PL"' in html
    assert 'property="og:site_name" content="Ar — Radar gruntów"' in html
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
    assert "#2EE6B8" in logo.text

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
    assert "http://www.sitemaps.org/schemas/sitemap/0.9" in body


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
        assert "Ar — Radar gruntów" in response.text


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
