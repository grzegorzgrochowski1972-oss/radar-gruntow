"""Przetargi publiczne.

KOWR i BIP gmin publikują ogłoszenia jako strony HTML i PDF-y, bez stabilnego
publicznego API. Nie scrapujemy portali ogłoszeniowych (Otodom, OLX i podobne).

Żeby dodać źródło, zaimplementuj TenderProvider.fetch() i dopisz je do PROVIDERS.
Każda pozycja musi mieć url do oryginalnego ogłoszenia, cenę wywoławczą tylko
wtedy, gdy jest w tekście ogłoszenia, oraz identyfikator działki tylko wtedy,
gdy da się go odczytać — nigdy uzupełniany z domysłu.
"""

from __future__ import annotations

from typing import Protocol


class TenderProvider(Protocol):
    id: str
    name: str

    def fetch(self) -> list[dict]:
        """Zwróć ogłoszenia albo rzuć wyjątek, gdy źródło jest niedostępne."""


PROVIDERS: list[TenderProvider] = []

PUBLIC_LINKS = [
    {
        "title": "KOWR — serwis gov.pl",
        "url": "https://www.gov.pl/web/kowr",
        "note": "Ogłoszenia oddziałów terenowych. Brak otwartego API do pobrania listy.",
    },
    {
        "title": "Działki w zasobie KOWR (WMS GUGiK)",
        "url": "https://mapy.geoportal.gov.pl/wss/ext/kowr",
        "note": "Warstwa mówi, czy działka jest w zasobie, a nie czy jest wystawiona na przetarg.",
    },
    {
        "title": "BIP gmin — biuletyny",
        "url": "https://www.gov.pl/web/bip",
        "note": "Przetargi gminne są w osobnych biuletynach. Parser PDF jest punktem rozszerzenia.",
    },
]


def tender_status() -> dict:
    items: list[dict] = []
    errors: list[dict] = []
    for provider in PROVIDERS:
        try:
            items.extend(provider.fetch())
        except Exception as exc:  # źródło publiczne może paść, lista i tak wraca
            errors.append({"id": provider.id, "name": provider.name, "error": str(exc)})
    return {
        "status": "extension_point" if not items else "ok",
        "message": (
            "Automatyczne pobieranie ogłoszeń BIP i KOWR nie jest podłączone. "
            "Te strony nie mają jednego, stabilnego API, a treść ogłoszeń siedzi w PDF-ach. "
            "Aplikacja nie zmyśla przetargów i nie pobiera portali komercyjnych."
            if not items
            else "Pobrano ogłoszenia z podłączonych źródeł publicznych."
        ),
        "links": PUBLIC_LINKS,
        "items": items,
        "errors": errors,
        "how_to_extend": (
            "Dodaj klasę z metodą fetch() w app/tenders.py i wstaw ją do listy PROVIDERS. "
            "Zwracaj tylko pola odczytane z ogłoszenia: url, title, price_total, area_m2, "
            "teryt, deadline, source_name."
        ),
    }
