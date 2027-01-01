import os
import re
from pathlib import Path

_HERE = Path(__file__).resolve()
STATIC_DIR = _HERE.parent / "static"


def _schema_path() -> Path:
    override = os.environ.get("SCHEMA_PATH")
    if override:
        return Path(override)
    candidates = [
        _HERE.parents[2] / "sql" / "01_schema.sql",
        _HERE.parents[1] / "sql" / "01_schema.sql",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


SCHEMA_PATH = _schema_path()

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://land:land@localhost:5432/land_flip",
)

USER_AGENT = os.environ.get(
    "HTTP_USER_AGENT",
    "RadarGruntow/0.1 (analiza dzialek, publiczne uslugi GUGiK)",
)

ULDK_URL = os.environ.get("ULDK_URL", "https://uldk.gugik.gov.pl/")
KIEG_WMS = os.environ.get(
    "KIEG_WMS",
    "https://integracja.gugik.gov.pl/cgi-bin/KrajowaIntegracjaEwidencjiGruntow",
)
KIMPZP_WMS = os.environ.get(
    "KIMPZP_WMS",
    "https://mapy.geoportal.gov.pl/wss/ext/KrajowaIntegracjaMiejscowychPlanowZagospodarowaniaPrzestrzennego",
)
PLAN_OGOLNY_WMS = os.environ.get(
    "PLAN_OGOLNY_WMS",
    "https://mapy.geoportal.gov.pl/wss/ext/PlanyOgolneGmin",
)
KIUT_WMS = os.environ.get(
    "KIUT_WMS",
    "https://integracja.gugik.gov.pl/cgi-bin/KrajowaIntegracjaUzbrojeniaTerenu",
)
KOWR_WMS = os.environ.get("KOWR_WMS", "https://mapy.geoportal.gov.pl/wss/ext/kowr")
RCN_WFS = os.environ.get("RCN_WFS", "https://mapy.geoportal.gov.pl/wss/service/rcn")
ISOK_WMS = os.environ.get(
    "ISOK_WMS",
    "https://wody.isok.gov.pl/wss/INSPIRE/INSPIRE_NZ_HY_MZPMRP_WMS",
)
GDOS_WFS = os.environ.get("GDOS_WFS", "https://sdi.gdos.gov.pl/wfs")
EZIUDP_URL = os.environ.get(
    "EZIUDP_URL",
    "https://integracja.gugik.gov.pl/eziudp/index.php",
)
EZIUDP_API_URL = os.environ.get(
    "EZIUDP_API_URL",
    "https://integracja.gugik.gov.pl/eziudp/api.php",
)
KINA_WMS = os.environ.get(
    "KINA_WMS",
    "https://mapy.geoportal.gov.pl/wss/ext/KrajowaIntegracjaNumeracjiAdresowej",
)

OSM_MAP_URL = os.environ.get("OSM_MAP_URL", "https://api.openstreetmap.org/api/0.6/map")
# Zapas, gdy API mapy OSM odrzuci zbyt duże okno. Puste odpowiedzi ze serwera
# bez aktualnej bazy (np. stempel czasu „119224”) są odrzucane w services.
OVERPASS_ENDPOINTS = [
    item.strip()
    for item in os.environ.get(
        "OVERPASS_ENDPOINTS",
        ",".join(
            [
                "https://overpass-api.de/api/interpreter",
                "https://overpass.kumi.systems/api/interpreter",
                "https://overpass.private.coffee/api/interpreter",
                "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
            ]
        ),
    ).split(",")
    if item.strip()
]

# Oś jezdni w OSM / BDOT nie jest granicą pasa drogowego. 15 m łapie
# typową drogę gminną, której krawędź dochodzi do działki.
ROAD_TOUCH_M = float(os.environ.get("ROAD_TOUCH_M", "15"))
NEIGHBOR_RADIUS_M = float(os.environ.get("NEIGHBOR_RADIUS_M", "100"))
RCN_RADIUS_M = float(os.environ.get("RCN_RADIUS_M", "3000"))
RCN_MONTHS = int(os.environ.get("RCN_MONTHS", "36"))
HTTP_TIMEOUT = float(os.environ.get("HTTP_TIMEOUT", "25"))

SESSION_COOKIE_NAME = "rg_session"
SESSION_DAYS = 30
PASSWORD_RESET_MINUTES = 60
PASSWORD_MIN_LENGTH = 8


def public_base_url() -> str:
    return (os.environ.get("PUBLIC_BASE_URL") or "https://radargruntow.pl").rstrip("/")


def legal_settings() -> dict[str, str]:
    return {
        "company_name": os.environ.get("LEGAL_COMPANY_NAME") or "Ewa Grochowska",
        "nip": os.environ.get("LEGAL_NIP") or "[NIP do uzupełnienia]",
        "regon": (os.environ.get("LEGAL_REGON") or "").strip(),
        "address": os.environ.get("LEGAL_ADDRESS") or "ul. Brzozowa 4, 05-503 Baszkówka",
        "email": os.environ.get("LEGAL_EMAIL") or "kontakt@radargruntow.pl",
        "phone": os.environ.get("LEGAL_PHONE") or "+48 603 621 735",
    }


def paynow_api_key() -> str:
    return (os.environ.get("PAYNOW_API_KEY") or "").strip()


def paynow_signature_key() -> str:
    return (os.environ.get("PAYNOW_SIGNATURE_KEY") or "").strip()


def paynow_env() -> str:
    value = (os.environ.get("PAYNOW_ENV") or "production").strip().lower()
    if value == "sandbox":
        return "sandbox"
    return "production"


def paynow_enabled() -> bool:
    return bool(paynow_api_key() and paynow_signature_key())


def email_from() -> str:
    return os.environ.get("EMAIL_FROM") or "Radar Gruntów <kontakt@radargruntow.pl>"


def resend_api_key() -> str:
    return (os.environ.get("RESEND_API_KEY") or "").strip()


def inbound_mail_domain() -> str:
    return (os.environ.get("INBOUND_MAIL_DOMAIN") or "in.radargruntow.pl").strip().lower().rstrip(".")


def resend_inbound_webhook_secret() -> str:
    return (os.environ.get("RESEND_INBOUND_WEBHOOK_SECRET") or "").strip()


def inbound_webhook_secret() -> str:
    return (os.environ.get("INBOUND_WEBHOOK_SECRET") or "").strip()


def fakturownia_domain() -> str:
    raw = (os.environ.get("FAKTUROWNIA_DOMAIN") or "").strip().lower()
    raw = raw.removeprefix("https://").removeprefix("http://")
    raw = raw.split("/")[0]
    if raw.endswith(".fakturownia.pl"):
        raw = raw[: -len(".fakturownia.pl")]
    return raw.strip(".")


def fakturownia_api_token() -> str:
    return (os.environ.get("FAKTUROWNIA_API_TOKEN") or "").strip()


def fakturownia_enabled() -> bool:
    return bool(fakturownia_domain() and fakturownia_api_token())


def fakturownia_base_url() -> str:
    domain = fakturownia_domain()
    if not domain:
        return ""
    return f"https://{domain}.fakturownia.pl"


def invoice_seller() -> dict[str, str]:
    """Dane sprzedawcy na fakturze. LEGAL_* ma pierwszeństwo, potem dane JDG."""
    legal = legal_settings()
    name = (legal.get("company_name") or "").strip()
    if not name or name == "Ewa Grochowska":
        name = "Ewa Grochowska-Zalewska"
    nip_digits = "".join(ch for ch in (legal.get("nip") or "") if ch.isdigit())
    nip = nip_digits if len(nip_digits) == 10 else "1230265748"
    address = (legal.get("address") or "").strip() or "ul. Brzozowa 4, 05-503 Baszkówka"
    street, post_code, city = split_pl_address(address)
    return {
        "name": name,
        "nip": nip,
        "street": street or address,
        "post_code": post_code,
        "city": city,
        "email": (legal.get("email") or "").strip(),
    }


def newsletter_owner_email() -> str:
    raw = (os.environ.get("NEWSLETTER_OWNER_EMAIL") or "").strip()
    if raw:
        return raw.lower()
    return (legal_settings().get("email") or "kontakt@radargruntow.pl").strip().lower()


def newsletter_approval_required_issues() -> int:
    raw = (os.environ.get("NEWSLETTER_APPROVAL_REQUIRED_ISSUES") or "2").strip()
    try:
        value = int(raw)
    except ValueError:
        return 2
    return max(0, value)


def newsletter_signing_secret() -> str:
    raw = (os.environ.get("NEWSLETTER_SIGNING_SECRET") or "").strip()
    if raw:
        return raw
    # Zapas na czas testów i pierwsze wdrożenie. Na produkcji ustaw własny sekret.
    material = (os.environ.get("DATABASE_URL") or DATABASE_URL) + "|newsletter"
    import hashlib

    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def newsletter_llm_api_key() -> str:
    return (os.environ.get("NEWSLETTER_LLM_API_KEY") or "").strip()


def newsletter_llm_base_url() -> str:
    return (os.environ.get("NEWSLETTER_LLM_BASE_URL") or "https://api.openai.com/v1").rstrip("/")


def newsletter_llm_model() -> str:
    return (os.environ.get("NEWSLETTER_LLM_MODEL") or "gpt-4o-mini").strip() or "gpt-4o-mini"


def resend_webhook_secret() -> str:
    return (
        os.environ.get("RESEND_WEBHOOK_SECRET")
        or os.environ.get("RESEND_INBOUND_WEBHOOK_SECRET")
        or ""
    ).strip()


def split_pl_address(address: str) -> tuple[str, str, str]:
    text = (address or "").strip()
    if not text:
        return "", "", ""
    match = re.search(r"(\d{2}-\d{3})\s+(.+)$", text)
    if not match:
        return text, "", ""
    street = text[: match.start()].rstrip(" ,")
    return street or text, match.group(1), match.group(2).strip()
