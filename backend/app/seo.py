"""SEO: robots, sitemap i kanoniczna domena produkcyjna."""

from __future__ import annotations

from urllib.parse import urlunsplit

CANONICAL_ORIGIN = "https://radargruntow.pl"
CANONICAL_HOST = "radargruntow.pl"
HEALTH_PATH = "/api/health"

REDIRECT_HOSTS = frozenset(
    {
        "radar-gruntow.pl",
        "www.radar-gruntow.pl",
        "www.radargruntow.pl",
    }
)

# Hosty, których nie wolno przekierowywać: testy, healthcheck i adres tymczasowy.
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

ROBOTS_TXT = (
    "User-agent: *\n"
    "Allow: /\n"
    "Sitemap: https://radargruntow.pl/sitemap.xml\n"
)

SITEMAP_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    "  <url>\n"
    "    <loc>https://radargruntow.pl/</loc>\n"
    "  </url>\n"
    "  <url>\n"
    "    <loc>https://radargruntow.pl/regulamin</loc>\n"
    "  </url>\n"
    "  <url>\n"
    "    <loc>https://radargruntow.pl/polityka-prywatnosci</loc>\n"
    "  </url>\n"
    "  <url>\n"
    "    <loc>https://radargruntow.pl/kontakt</loc>\n"
    "  </url>\n"
    "  <url>\n"
    "    <loc>https://radargruntow.pl/newsletter</loc>\n"
    "  </url>\n"
    "</urlset>\n"
)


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
