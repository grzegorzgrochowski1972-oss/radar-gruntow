"""Nazwa produktu widoczna dla użytkownika. Identyfikatory kodu zostają bez zmian."""

SITE_NAME = "Radar Gruntów"
SITE_NAME_LOCATIVE = "Radarze Gruntów"
SITE_NAME_GENITIVE = "Radaru Gruntów"
SITE_TAGLINE = "Analiza działek z mapą, planami i cenami"
SITE_ORIGIN = "https://radargruntow.pl"
LOGO_MARK_ALT = "Znak Radar Gruntów"


def email_brand_header() -> str:
    return (
        '<p style="margin:0 0 12px;line-height:36px">'
        f'<img src="{SITE_ORIGIN}/static/icon-192.png" width="36" height="36" '
        f'alt="{LOGO_MARK_ALT}" style="vertical-align:middle;border:0;border-radius:8px" />'
        f'<span style="color:#0D5C5C;font-weight:700;vertical-align:middle;margin-left:8px">{SITE_NAME}</span>'
        "</p>"
    )
