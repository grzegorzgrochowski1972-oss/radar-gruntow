"""Parser przetargów nie zgaduje ceny, terminu ani TERYT."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.tenders import (
    classify_kind,
    parse_amw_cards,
    parse_bip_land_sales,
    parse_eto_announcements,
    parse_komornik_cards,
    parse_konstancin_tables,
    parse_kowr_schedule,
    parse_pkp_cards,
    parse_rss_land_sales,
    parse_spa_articles,
    refresh_tenders,
    reset_tender_cache,
    _dedupe,
    _is_land_sale,
)

FIXTURES = Path(__file__).parent / "fixtures" / "tenders"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_html_parser_keeps_land_sale_and_skips_lease_and_portals():
    html = _read("grojec_przetargi.html")
    parsed = parse_bip_land_sales(
        html,
        page_url="https://bip.grojecmiasto.pl/wiadomosci/15329/przetargi_na_nieruchomosci",
        source_name="BIP Grójec",
    )
    titles = " ".join(item["title"].lower() for item in parsed)
    assert "dzierżaw" not in titles
    assert "wynajem" not in titles
    assert all("otodom" not in item["url"] and "olx" not in item["url"] for item in parsed)
    wykaz = parse_bip_land_sales(
        _read("grojec_wykazy.html"),
        page_url="https://bip.grojecmiasto.pl/struktura/1/3013/dokumenty/15330/lista/1",
        source_name="BIP Grójec wykazy",
    )
    assert all(item["url"].startswith("https://") for item in wykaz)


def test_rss_parser_reads_only_titles_present_in_the_feed():
    items = parse_rss_land_sales(
        _read("piaseczno_rss.html"),
        page_url="https://bip.piaseczno.eu/rss",
        source={"name": "BIP Piaseczno — RSS", "powiat": "piaseczyński", "gmina": "Piaseczno"},
    )
    assert all(item["source_name"] == "BIP Piaseczno — RSS" for item in items)
    assert all(item["teryt"] is None or "_" in item["teryt"] for item in items)


def test_spa_parser_reads_grodzisk_api_titles():
    items = parse_spa_articles(
        _read("spa_grodzisk.json"),
        page_url="https://bip.grodzisk.pl/m,5552,ogloszenia-wydzialu-gospodarki-nieruchomosciami.html",
        source={"name": "BIP Grodzisk", "powiat": "grodziski", "gmina": "Grodzisk Mazowiecki"},
    )
    assert items
    assert any(item["kind"] == "wykaz" for item in items)
    assert all("dzierżaw" not in item["title"].lower() for item in items)
    assert all(item["url"].startswith("https://bip.grodzisk.pl/") for item in items)
    sprzedaz = [item for item in items if "sprzeda" in item["title"].lower() or "zbyc" in item["title"].lower()]
    assert sprzedaz


def test_konstancin_tables_read_price_and_deadline_only_when_present():
    items = parse_konstancin_tables(
        _read("konstancin.html"),
        page_url="https://bip.konstancinjeziorna.pl/przetargi-nieruchomosci/1/5",
        source={"name": "BIP Konstancin", "powiat": "piaseczyński", "gmina": "Konstancin-Jeziorna"},
    )
    assert items
    assert items
    priced = [item for item in items if item["price_total"]]
    assert priced
    assert all(item["deadline"] for item in priced)
    assert all("lokalu" not in item["title"].lower() for item in items)


def test_eto_parser_keeps_warsaw_land_sales():
    items = parse_eto_announcements(
        _read("eto.html"),
        page_url="https://eto.um.warszawa.pl/category/158/announcement",
        source={"name": "ETO Warszawa", "powiat": "warszawski", "gmina": "Warszawa"},
    )
    assert items
    assert any("gruntow" in item["title"].lower() or "działk" in item["title"].lower() for item in items)
    assert all(item["url"].startswith("https://eto.um.warszawa.pl/") for item in items)


def test_komornik_parser_keeps_mazovian_land_cards():
    items = parse_komornik_cards(
        _read("komornik.html"),
        page_url="https://licytacje.komornik.pl/wyszukiwarka-licytacji?province=mazowieckie",
        source={"name": "Licytacje komornicze", "platform": "komornik"},
    )
    assert items
    assert all(item["kind"] == "licytacja komornicza" for item in items)
    assert all("/licytacje/" in item["url"] for item in items)
    priced = [item for item in items if item["price_total"]]
    assert priced
    assert any(item["deadline"] == "2026-12-31" for item in items)
    assert any("działk" in item["title"].lower() or "grunt" in item["title"].lower() for item in items)
    assert all("ciechanow" not in item["title"].lower() for item in items)


def test_amw_and_pkp_skip_leases_and_other_voivodeships():
    amw = parse_amw_cards(
        _read("amw.html"),
        page_url="https://amw.com.pl/pl/nieruchomosci/przetargi-nieruchomosci",
        source={"name": "AMW"},
    )
    assert all("najem" not in (item["title"] + " ").lower() for item in amw)
    pkp_html = """
    <div>Nazwa: Działka nr 12/4 w Piasecznie
    Data ogłoszenia przetargu: 2026-12-23
    Termin składania ofert: 2027-01-25
    Województwo: mazowieckie
    Miejscowość: Piaseczno
    Kategoria: Sprzedaż
    Cena wywoławcza: 188.000 zł</div>
    <div>Nazwa: Lokal mieszkalny w Werkowie 22/4
    Województwo: wielkopolskie
    Cena wywoławcza: 75000.00 zł</div>
    """
    pkp = parse_pkp_cards(pkp_html, page_url="https://www.pkp.pl/pl/nieruchomosci-przetargi?menu=2", source={"name": "PKP"})
    assert len(pkp) == 1
    assert pkp[0]["price_total"] == 188000
    assert pkp[0]["deadline"] == "2027-01-25"


def test_classification_filtering_and_dedup():
    assert _is_land_sale("Ogłoszenie o sprzedaży działki nr 12")
    assert _is_land_sale("Wykaz nieruchomości przeznaczonych do sprzedaży w trybie przetargu")
    assert not _is_land_sale("Przetarg na dzierżawę działki rolnej")
    assert not _is_land_sale("Sprzedaż lokalu mieszkalnego nr 4")
    assert classify_kind("Wykaz nieruchomości przeznaczonych do sprzedaży") == "wykaz"
    assert classify_kind("Ogłoszenie o przetargu na sprzedaż działki") == "przetarg"
    items = _dedupe(
        [
            {"title": "Sprzedaż działki 1", "url": "https://bip.example.pl/a", "deadline": "2027-01-20"},
            {"title": "Sprzedaż działki 1", "url": "https://bip.example.pl/a/", "deadline": "2027-01-20"},
            {"title": "Sprzedaż działki 1", "url": "https://bip.example.pl/b", "deadline": "2027-01-20"},
            {"title": "Sprzedaż działki 2", "url": "https://bip.example.pl/c", "deadline": "2027-01-21"},
        ]
    )
    assert len(items) == 2


def test_kowr_parser_still_skips_lease_rows():
    text = """
1 2026-12-17 11:00 SZ Krasne lub ZOOM* mławski Lipowiec Kościelny Rumoka 550 sprzedaż ustny nieograniczony niezabudowana 0,43 16 200,00 zł SZ Krasne US/152/PFZ/2026
6 2027-01-15 10:00 OT w Warszawie piaseczyński Piaseczno Karolin PGR 8/6 dzierżawa ustny ograniczony niezabudowana 4,9493 28,00 dt EK UD/033/004/2026
"""
    items = parse_kowr_schedule(text, source_url="https://www.gov.pl/attachment/test", source_name="KOWR")
    assert len(items) == 1
    assert items[0]["price_total"] == 16200
    assert items[0]["teryt"] is None


def test_endpoint_shape_cache_and_failing_source(monkeypatch):
    class Known:
        id = "known"
        name = "BIP test"
        url = "https://bip.example.pl/lista"

        def fetch(self):
            return [
                {
                    "title": "Sprzedaż działki 140605_5.0041.26",
                    "url": "https://bip.example.pl/ogloszenie",
                    "source_name": "BIP test",
                    "price_total": 80000,
                    "area_m2": None,
                    "teryt": "140605_5.0041.26",
                    "deadline": "2027-01-20",
                    "county": "grójecki",
                }
            ]

    class Broken:
        id = "broken"
        name = "Źródło niedostępne"
        url = "https://bip.example.pl/brak"

        def fetch(self):
            raise RuntimeError("brak odpowiedzi")

    calls = {"n": 0}
    original = Known.fetch

    def counted(self):
        calls["n"] += 1
        return original(self)

    Known.fetch = counted
    monkeypatch.setattr("app.tenders.PROVIDERS", [Known(), Broken()])
    reset_tender_cache()
    client = TestClient(app)
    first = client.get("/api/tenders")
    second = client.get("/api/tenders")
    assert first.status_code == 200
    body = first.json()
    assert body["status"] == "ok"
    assert body["items"][0]["kind"] == "przetarg"
    assert body["sources"]
    assert {row["status"] for row in body["sources"]} == {"ok", "error"}
    assert body["sources_total"] == 2
    assert body["refreshed_at"]
    assert body["links"]
    assert second.json()["items"][0]["url"] == body["items"][0]["url"]
    assert calls["n"] == 1
    reset_tender_cache()
    refresh_tenders()
    assert calls["n"] == 2
