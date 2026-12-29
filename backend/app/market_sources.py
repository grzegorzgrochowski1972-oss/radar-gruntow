"""Źródła ogłoszeń działek do automatycznego skanowania.

Każde źródło ma flagę enabled. Włączone są tylko te, które same udostępniają
kanał RSS albo otwarte dane do ponownego wykorzystania. Portale, których
regulamin zabrania automatycznego pobierania, zostają wyłączone — link z nich
nadal można wkleić ręcznie w panelu ogłoszeń prywatnych.
"""

from __future__ import annotations

MARKET_USER_AGENT = "Ar - Radar gruntow (+https://radargruntow.pl)"

# platform:
#   open_json — publiczny zrzut JSON (otwarte dane)
#   rss       — kanał RSS/Atom
#   html      — publiczna strona listy; używane tylko gdy enabled=True

SOURCES: list[dict] = [
    {
        "id": "tu-zamieszkam-dane",
        "name": "tu-zamieszkam.pl — otwarte dane przetargów gminnych",
        "url": "https://tu-zamieszkam.pl/przetargi/dane.json",
        "platform": "open_json",
        "enabled": True,
        "homepage": "https://tu-zamieszkam.pl/",
        "license": "CC BY 4.0",
        "attribution": "tu-zamieszkam.pl",
        "reason": (
            "Serwis publikuje katalog jako otwarte dane JSON/CSV na licencji CC BY 4.0 "
            "i wprost pozwala na ponowne wykorzystanie, także komercyjne, z podaniem źródła. "
            "robots.txt dopuszcza pobieranie. Bierzemy tylko rekordy działek i gruntów."
        ),
    },
    {
        "id": "tu-zamieszkam-rss",
        "name": "tu-zamieszkam.pl — RSS nadchodzących przetargów",
        "url": "https://tu-zamieszkam.pl/przetargi/feed.xml",
        "platform": "rss",
        "enabled": True,
        "homepage": "https://tu-zamieszkam.pl/",
        "license": "CC BY 4.0",
        "attribution": "tu-zamieszkam.pl",
        "reason": (
            "Kanał RSS jest wystawiony do subskrypcji nowych ogłoszeń. "
            "Uzupełnia zrzut JSON o najnowsze pozycje. robots.txt dopuszcza pobieranie."
        ),
    },
    {
        "id": "olx",
        "name": "OLX",
        "url": "https://www.olx.pl/nieruchomosci/dzialki/",
        "platform": "html",
        "enabled": False,
        "reason": (
            "Regulamin OLX zabrania agregowania i przetwarzania danych ogłoszeń "
            "oraz scrapingu bez zgody Grupy OLX. robots.txt dodatkowo wyłącza kanały RSS. "
            "Zostaje ręczne wklejenie linku albo treści alertu."
        ),
    },
    {
        "id": "otodom",
        "name": "Otodom",
        "url": "https://www.otodom.pl/",
        "platform": "html",
        "enabled": False,
        "reason": (
            "Regulamin Otodom (Grupa OLX) zabrania agregowania i przetwarzania danych "
            "w celu dalszego udostępniania. Zostaje ręczne wklejenie linku albo treści alertu."
        ),
    },
    {
        "id": "gratka",
        "name": "Gratka",
        "url": "https://gratka.pl/nieruchomosci/dzialki",
        "platform": "html",
        "enabled": False,
        "reason": (
            "Regulamin Grupy Morizon-Gratka zabrania używania zautomatyzowanych systemów "
            "do pozyskiwania danych w celach komercyjnych. Publiczny plik rss-listings.xml "
            "nie znosi tego zakazu. Zostaje ręczne wklejenie linku."
        ),
    },
    {
        "id": "morizon",
        "name": "Morizon",
        "url": "https://www.morizon.pl/",
        "platform": "html",
        "enabled": False,
        "reason": (
            "Ten sam regulamin Grupy Morizon-Gratka zabrania screen scrapingu. "
            "Zostaje ręczne wklejenie linku."
        ),
    },
    {
        "id": "adresowo",
        "name": "Adresowo",
        "url": "https://adresowo.pl/dzialki/",
        "platform": "html",
        "enabled": False,
        "reason": (
            "Regulamin Adresowo zabrania parsowania serwisu botami i kopiowania treści ogłoszeń. "
            "Zostaje ręczne wklejenie linku."
        ),
    },
    {
        "id": "nieruchomosci-online",
        "name": "Nieruchomości-online",
        "url": "https://www.nieruchomosci-online.pl/",
        "platform": "html",
        "enabled": False,
        "reason": (
            "Regulamin (§14a) zabrania automatycznego pobierania, kopiowania i analizowania danych, "
            "w tym botami i crawlerami. Zostaje ręczne wklejenie linku."
        ),
    },
    {
        "id": "tabelaofert",
        "name": "Tabelaofert",
        "url": "https://tabelaofert.pl/dzialki-na-sprzedaz",
        "platform": "html",
        "enabled": False,
        "reason": (
            "Regulamin ogranicza korzystanie z treści do własnego niekomercyjnego użytku "
            "i zabrania innego korzystania z bazy bez pisemnej zgody. Zostaje ręczne wklejenie linku."
        ),
    },
    {
        "id": "domiporta",
        "name": "Domiporta",
        "url": "https://www.domiporta.pl/",
        "platform": "html",
        "enabled": False,
        "reason": (
            "robots.txt wyłącza klienta Scrapy, a regulamin nie daje zgody na automatyczne "
            "zbieranie ogłoszeń do dalszego udostępniania. Zostaje ręczne wklejenie linku."
        ),
    },
    {
        "id": "sprzedajemy",
        "name": "Sprzedajemy.pl",
        "url": "https://sprzedajemy.pl/",
        "platform": "html",
        "enabled": False,
        "reason": (
            "robots.txt blokuje klientów oznaczonych jako aggregator, wget i Python-urllib. "
            "Regulamin nie pozwala na zewnętrzne narzędzia odczytu stron. Zostaje ręczne wklejenie."
        ),
    },
    {
        "id": "lento",
        "name": "Lento.pl",
        "url": "https://www.lento.pl/",
        "platform": "html",
        "enabled": False,
        "reason": (
            "Brak kanału RSS do ponownego wykorzystania, a serwis stawia wyzwanie antybotowe "
            "adresom centrów danych. Automatyczne obchodzenie takiej blokady nie jest stosowane. "
            "Zostaje ręczne wklejenie linku."
        ),
    },
    {
        "id": "dzialkioferty",
        "name": "DzialkiOferty.pl",
        "url": "https://dzialkioferty.pl/oferty/",
        "platform": "html",
        "enabled": False,
        "reason": (
            "Regulamin (pkt 6.2) zabrania masowego, zautomatyzowanego pobierania istotnej części bazy "
            "bez zgody administratora. RSS jest dla partnerów po kontakcie. Źródło zostaje wyłączone."
        ),
    },
]


def enabled_sources() -> list[dict]:
    return [source for source in SOURCES if source.get("enabled")]


def source_by_id(source_id: str) -> dict | None:
    for source in SOURCES:
        if source["id"] == source_id:
            return source
    return None


def public_source_catalog() -> list[dict]:
    return [
        {
            "id": source["id"],
            "name": source["name"],
            "enabled": bool(source.get("enabled")),
            "platform": source.get("platform"),
            "reason": source.get("reason"),
            "license": source.get("license"),
            "attribution": source.get("attribution"),
            "homepage": source.get("homepage") or source.get("url"),
        }
        for source in SOURCES
    ]
