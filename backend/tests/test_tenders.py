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
    item_in_target_area,
    _area_m2,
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
    ciechanow = [item for item in items if "ciechanow" in item["title"].lower()]
    assert ciechanow
    assert all(
        not item_in_target_area(
            {
                **item,
                "source_powiat": None,
                "source_gmina": None,
            }
        )
        for item in ciechanow
    )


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


def test_area_parser_reads_units_and_rejects_noise():
    assert _area_m2("powierzchnia 1 234,56 m²") == 1234.6
    assert _area_m2("działka 0,1234 ha") == 1234.0
    assert _area_m2("grunt 12 a") == 1200.0
    assert _area_m2("12 arów") == 1200.0
    assert _area_m2("850 m kw.") == 850.0
    assert _area_m2("dom 49 m2, działka 0,5446 ha") == 5446.0
    assert _area_m2("c68209cd-d507-4bf1-86b4-1c69711ac65a") is None
    assert _area_m2("12 a") == 1200.0
    assert _area_m2("321m.kw") == 321.0
    assert _area_m2("udział 1/1 nieruchomości gruntowej") is None
    assert _area_m2("działka nr 1/1") is None
    assert _area_m2("1 m²") is None
    assert _area_m2("nieruchomość gruntowa BAW1M2xA3qm7Pp7UtjaR6v4wi0") is None
    assert _area_m2("Cena wywołania 26 250,00 zł") is None


def test_target_area_keeps_ring_and_drops_distant_counties():
    local = {
        "title": "Sprzedaż działki w Piasecznie",
        "powiat": "piaseczyński",
        "gmina": "Piaseczno",
        "source_powiat": "piaseczyński",
        "source_gmina": "Piaseczno",
    }
    cieszyn = {
        "title": "Sprzedaż KOWR, powiat cieszyński, Strumień Drogomyśl 762/1",
        "county": "cieszyński",
        "source_powiat": None,
        "source_gmina": None,
    }
    ciechanow = {
        "title": "Sprzedaż KOWR, powiat ciechanowski, Ciechanów",
        "county": "ciechanowski",
        "source_powiat": None,
        "source_gmina": None,
    }
    unknown_local = {
        "title": "Ogłoszenie o sprzedaży działki",
        "source_powiat": "grójecki",
        "source_gmina": "Grójec",
    }
    unknown_wide = {
        "title": "nieruchomość gruntowa",
        "source_powiat": None,
        "source_gmina": None,
    }
    teryt = {
        "title": "Działka",
        "teryt": "140605_5.0041.26",
        "source_powiat": None,
        "source_gmina": None,
    }
    assert item_in_target_area(local)
    assert item_in_target_area(unknown_local)
    assert item_in_target_area(teryt)
    assert not item_in_target_area(cieszyn)
    assert not item_in_target_area(ciechanow)
    assert not item_in_target_area(unknown_wide)


def test_tenders_scope_hides_outside_items_by_default(monkeypatch):
    class Mixed:
        id = "kowr-ot-warszawa"
        name = "KOWR OT Warszawa — harmonogram"
        url = "https://www.gov.pl/web/kowr/ot-warszawa2"

        def fetch(self):
            return [
                {
                    "title": "Sprzedaż KOWR, powiat piaseczyński, Piaseczno",
                    "url": "https://www.gov.pl/attachment/piaseczno",
                    "source_name": self.name,
                    "price_total": 100000,
                    "area_m2": 1200,
                    "teryt": None,
                    "deadline": "2027-02-01",
                    "county": "piaseczyński",
                },
                {
                    "title": "Sprzedaż KOWR, powiat cieszyński, Strumień Drogomyśl 762/1",
                    "url": "https://www.gov.pl/attachment/cieszyn",
                    "source_name": self.name,
                    "price_total": 90000,
                    "area_m2": 4300,
                    "teryt": None,
                    "deadline": "2027-02-02",
                    "county": "cieszyński",
                },
                {
                    "title": "Sprzedaż KOWR, powiat ciechanowski, Ciechanów",
                    "url": "https://www.gov.pl/attachment/ciechanow",
                    "source_name": self.name,
                    "price_total": 80000,
                    "area_m2": 1.0,
                    "teryt": None,
                    "deadline": "2027-02-03",
                    "county": "ciechanowski",
                },
            ]

    monkeypatch.setattr("app.tenders.PROVIDERS", [Mixed()])
    reset_tender_cache()
    client = TestClient(app)
    default = client.get("/api/tenders").json()
    titles = " ".join(item["title"] for item in default["items"])
    assert "piaseczyński" in titles
    assert "cieszyński" not in titles
    assert "ciechanowski" not in titles
    assert default["scope"] == "target"
    wide = client.get("/api/tenders?scope=all").json()
    wide_titles = " ".join(item["title"] for item in wide["items"])
    assert "cieszyński" in wide_titles
    assert "ciechanowski" in wide_titles
    ciechanow = next(item for item in wide["items"] if "ciechanowski" in item["title"])
    assert ciechanow["area_m2"] is None
    reset_tender_cache()


def test_tender_opportunity_uses_mocked_rcn(monkeypatch):
    class Known:
        id = "known-opportunity"
        name = "BIP test"
        url = "https://bip.example.pl/lista"

        def fetch(self):
            return [
                {
                    "title": "Sprzedaż działki w Grójcu",
                    "url": "https://bip.example.pl/okazja",
                    "source_name": self.name,
                    "price_total": 70000,
                    "area_m2": 1000,
                    "teryt": "140605_5.0041.26",
                    "deadline": "2027-03-01",
                    "county": "grójecki",
                    "gmina": "Grójec",
                },
                {
                    "title": "Sprzedaż działki droższej od mediany",
                    "url": "https://bip.example.pl/drogo",
                    "source_name": self.name,
                    "price_total": 90000,
                    "area_m2": 1000,
                    "teryt": "140605_5.0041.27",
                    "deadline": "2027-03-02",
                    "county": "grójecki",
                    "gmina": "Grójec",
                },
                {
                    "title": "Sprzedaż działki bez powierzchni",
                    "url": "https://bip.example.pl/bez-powierzchni",
                    "source_name": self.name,
                    "price_total": 70000,
                    "area_m2": None,
                    "teryt": "140605_5.0041.28",
                    "deadline": "2027-03-03",
                    "county": "grójecki",
                    "gmina": "Grójec",
                },
                {
                    "title": "Sprzedaż działki z małą próbą RCN",
                    "url": "https://bip.example.pl/malo",
                    "source_name": self.name,
                    "price_total": 70000,
                    "area_m2": 1000,
                    "teryt": "140605_5.0041.29",
                    "deadline": "2027-03-04",
                    "county": "grójecki",
                    "gmina": "Grójec",
                },
            ]

    def fake_rcn(item):
        if item.get("teryt") == "140605_5.0041.29":
            return {
                "ready": True,
                "median_per_m2": 100,
                "transactions": 2,
                "label": "mediana RCN działek niezabudowanych w gminie Grójec (2 transakcje)",
            }
        return {
            "ready": True,
            "median_per_m2": 100,
            "transactions": 8,
            "label": "mediana RCN działek niezabudowanych w gminie Grójec (8 transakcji)",
        }

    monkeypatch.setattr("app.tenders.PROVIDERS", [Known()])
    monkeypatch.setattr("app.tenders._rcn_lookup_impl", fake_rcn)
    reset_tender_cache()
    client = TestClient(app)
    body = client.get("/api/tenders").json()
    by_url = {item["url"]: item for item in body["items"]}
    deal = by_url["https://bip.example.pl/okazja"]
    assert deal["price_per_m2"] == 70
    assert deal["rcn_median_per_m2"] == 100
    assert deal["rcn_transactions"] == 8
    assert deal["discount_pct"] == 30
    assert deal["is_opportunity"] is True
    assert "gminie Grójec" in deal["rcn_basis_label"]
    dear = by_url["https://bip.example.pl/drogo"]
    assert dear["discount_pct"] == 10
    assert dear["is_opportunity"] is False
    missing = by_url["https://bip.example.pl/bez-powierzchni"]
    assert missing["rcn_median_per_m2"] is None
    assert missing["discount_pct"] is None
    assert missing["is_opportunity"] is None
    assert missing["rcn_note"] == "Brak danych do porównania z RCN"
    thin = by_url["https://bip.example.pl/malo"]
    assert thin["rcn_median_per_m2"] is None
    assert thin["discount_pct"] is None
    assert thin["is_opportunity"] is None
    only = client.get("/api/tenders?only_opportunities=1").json()
    assert [item["url"] for item in only["items"]] == ["https://bip.example.pl/okazja"]
    assert only["only_opportunities"] is True
    assert only["min_discount"] == 30
    assert deal["opportunity_threshold_pct"] == 30
    reset_tender_cache()


def test_tender_opportunity_threshold_is_configurable(monkeypatch):
    class Known:
        id = "known-threshold"
        name = "BIP test"
        url = "https://bip.example.pl/lista"

        def fetch(self):
            return [
                {
                    "title": "Sprzedaż działki z rabatem 25 procent",
                    "url": "https://bip.example.pl/rabat-25",
                    "source_name": self.name,
                    "price_total": 75000,
                    "area_m2": 1000,
                    "teryt": "140605_5.0041.31",
                    "deadline": "2027-04-01",
                    "county": "grójecki",
                    "gmina": "Grójec",
                },
                {
                    "title": "Sprzedaż działki z rabatem 35 procent",
                    "url": "https://bip.example.pl/rabat-35",
                    "source_name": self.name,
                    "price_total": 65000,
                    "area_m2": 1000,
                    "teryt": "140605_5.0041.32",
                    "deadline": "2027-04-02",
                    "county": "grójecki",
                    "gmina": "Grójec",
                },
            ]

    monkeypatch.setattr("app.tenders.PROVIDERS", [Known()])
    monkeypatch.setattr(
        "app.tenders._rcn_lookup_impl",
        lambda item: {
            "ready": True,
            "median_per_m2": 100,
            "transactions": 6,
            "label": "mediana RCN działek niezabudowanych w gminie Grójec (6 transakcji)",
        },
    )
    reset_tender_cache()
    client = TestClient(app)
    default = client.get("/api/tenders").json()
    by_url = {item["url"]: item for item in default["items"]}
    mild = by_url["https://bip.example.pl/rabat-25"]
    deep = by_url["https://bip.example.pl/rabat-35"]
    assert mild["discount_pct"] == 25
    assert deep["discount_pct"] == 35
    assert mild["is_opportunity"] is False
    assert deep["is_opportunity"] is True
    assert default["min_discount"] == 30
    default_only = client.get("/api/tenders?only_opportunities=1").json()
    assert [item["url"] for item in default_only["items"]] == ["https://bip.example.pl/rabat-35"]

    wider = client.get("/api/tenders?min_discount=20").json()
    wider_by_url = {item["url"]: item for item in wider["items"]}
    assert wider["min_discount"] == 20
    assert wider_by_url["https://bip.example.pl/rabat-25"]["is_opportunity"] is True
    assert wider_by_url["https://bip.example.pl/rabat-35"]["is_opportunity"] is True
    assert wider_by_url["https://bip.example.pl/rabat-25"]["discount_pct"] == 25
    wider_only = client.get("/api/tenders?only_opportunities=1&min_discount=20").json()
    assert {item["url"] for item in wider_only["items"]} == {
        "https://bip.example.pl/rabat-25",
        "https://bip.example.pl/rabat-35",
    }
    reset_tender_cache()


def test_price_parser_keeps_polish_decimals():
    from app.tender_enrich import extract_fields, parse_pln_amount
    from app.tenders import _price_pln

    assert parse_pln_amount("118 080,00") == 118080.00
    assert parse_pln_amount("118.080,00") == 118080.00
    assert parse_pln_amount("118\u00a0080,00") == 118080.00
    assert parse_pln_amount("118\u202f080,00") == 118080.00
    assert parse_pln_amount("118080,50") == 118080.50
    assert parse_pln_amount("11.808.000,00") == 11808000.00
    assert parse_pln_amount("11.808.000,50") == 11808000.50
    assert _price_pln("Cena wywoławcza 118 080,00 zł") == 118080.00
    assert _price_pln("Cena wywoławcza 118.080,00 zł netto") == 118080.00
    assert _price_pln("Cena wywoławcza 118 080 złotych") == 118080.00
    assert _price_pln("11.808.000,00 zł") == 11808000.00
    labeled = extract_fields("Cena wywoławcza obu nieruchomości łącznie wynosi: 11.808.000,00 zł brutto")
    assert labeled["price_total"] == 11808000.00
    assert labeled["price_note"] == "brutto"


def test_implausible_rate_hides_discount(monkeypatch):
    from app.tenders import _with_opportunity

    monkeypatch.setattr(
        "app.tenders._rcn_lookup_impl",
        lambda item: {
            "ready": True,
            "median_per_m2": 100,
            "transactions": 5,
            "label": "mediana RCN",
        },
    )
    item = {
        "title": "Sprzedaż",
        "price_total": 11808000,
        "area_m2": 131,
        "teryt": "141802_5.0014.1",
        "gmina": "Piaseczno",
    }
    result = _with_opportunity(item)
    assert result["discount_pct"] is None
    assert result["rcn_median_per_m2"] is None
    assert result["is_opportunity"] is None
    assert result["rcn_note"] == "Cena lub powierzchnia wymaga sprawdzenia w ogłoszeniu"


def test_detail_text_reads_price_area_parcel_and_obreb():
    from app.tender_enrich import extract_fields
    from app.tenders import _area_m2

    fields = extract_fields(_read("detail_raszyn.html"))
    assert fields["price_total"] == 180000
    assert fields["price_note"] == "netto"
    assert fields["parcel_numbers"] == ["179/3"]
    assert fields["obreb"].lower().startswith("dawidy")
    assert fields["gmina"].lower().startswith("raszyn")
    assert _area_m2(fields["text"]) == 1250.0

    pdf = extract_fields(_read("detail_pdf.txt"))
    assert pdf["price_total"] == 250000
    assert pdf["price_note"] == "brutto"
    assert pdf["parcel_numbers"] == ["325"]
    assert pdf["kw_number"] == "WA1M/00020686/8"
    assert _area_m2(pdf["text"]) == 2800.0


def test_scanned_pdf_is_skipped_with_note():
    from app.tender_enrich import bytes_to_text

    payload = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    text, note = bytes_to_text(payload, "application/pdf", "https://example.test/skan.pdf")
    assert text is None
    assert note == "Załącznik PDF nie zawiera tekstu do odczytu."


def test_komornik_card_keeps_location_from_the_auction_card():
    items = parse_komornik_cards(
        _read("komornik_card.html"),
        page_url="https://licytacje.komornik.pl/wyszukiwarka-licytacji?province=mazowieckie",
        source={"name": "Licytacje komornicze", "platform": "komornik"},
    )
    assert len(items) == 1
    assert items[0]["price_total"] == 143333.33
    assert "Piekut" in (items[0].get("location_text") or "")
    assert item_in_target_area({**items[0], "source_powiat": None, "source_gmina": None})


def test_enrichment_resolves_teryt_and_opportunity(monkeypatch):
    from app.tenders import _enrich_one, _resolve_item_parcels, _with_opportunity, _with_threshold

    html = _read("detail_raszyn.html")

    class Response:
        def __init__(self, url, content, content_type):
            self.url = url
            self.content = content
            self.text = content.decode("utf-8")
            self.headers = {"content-type": content_type}
            self.status_code = 200

    def fake_get(url):
        if str(url).endswith(".pdf"):
            return Response(url, _read("detail_pdf.txt").encode("utf-8"), "text/plain")
        return Response(url, html.encode("utf-8"), "text/html")

    monkeypatch.setattr("app.tenders._http_get", fake_get)
    monkeypatch.setattr("app.tenders.wait_for_host", lambda url: None)
    monkeypatch.setattr(
        "app.tenders._teryt_lookup_impl",
        lambda gmina, obreb, number: "142106_2.0001.179/3" if number == "179/3" else None,
    )
    monkeypatch.setattr(
        "app.tenders._rcn_lookup_impl",
        lambda item: {
            "ready": True,
            "median_per_m2": 200,
            "transactions": 5,
            "label": "mediana RCN działek niezabudowanych wokół działki (5 transakcji)",
        },
    )
    item = {
        "title": "Sprzedaż działki nr ew. 179/3 z obr. Dawidy gm. Raszyn",
        "url": "https://bip.example.pl/dzialka-179-3",
        "price_total": None,
        "area_m2": None,
        "teryt": None,
        "gmina": None,
        "county": "pruszkowski",
        "source_powiat": "pruszkowski",
        "source_gmina": None,
        "in_target_area": True,
    }
    enriched = _resolve_item_parcels(_enrich_one(item))
    assert enriched["price_total"] == 180000
    assert enriched["area_m2"] == 1250.0
    assert enriched["teryt"] == "142106_2.0001.179/3"
    compared = _with_threshold(_with_opportunity(enriched), 30)
    assert compared["price_per_m2"] == 144
    assert compared["discount_pct"] == 28
    assert compared["is_opportunity"] is False
    cheaper = _with_threshold(_with_opportunity(enriched), 20)
    assert cheaper["is_opportunity"] is True


def test_tender_stats_count_comparable_items(monkeypatch):
    class Known:
        id = "stats-source"
        name = "BIP test"
        url = "https://bip.example.pl/lista"

        def fetch(self):
            return [
                {
                    "title": "Sprzedaż działki w Grójcu",
                    "url": "https://bip.example.pl/stats",
                    "source_name": self.name,
                    "price_total": 70000,
                    "area_m2": 1000,
                    "teryt": "140605_5.0041.26",
                    "deadline": "2027-05-01",
                    "county": "grójecki",
                    "gmina": "Grójec",
                }
            ]

    monkeypatch.setattr("app.tenders.PROVIDERS", [Known()])
    monkeypatch.setattr(
        "app.tenders._rcn_lookup_impl",
        lambda item: {
            "ready": True,
            "median_per_m2": 100,
            "transactions": 4,
            "label": "mediana RCN działek niezabudowanych wokół działki (4 transakcje)",
        },
    )
    reset_tender_cache()
    body = TestClient(app).get("/api/tenders").json()
    assert body["stats"]["with_both"] == 1
    assert body["stats"]["with_teryt"] == 1
    assert body["stats"]["comparable"] == 1
    assert body["stats"]["opportunities"] == 1
    assert body["items"][0]["rcn_transactions"] == 4
    reset_tender_cache()


GLOSKOW_TITLE = (
    "Sprzedaż części nieruchomości gruntowej niezabudowanej położonej w Głoskowie, "
    "oznaczonej jako działka..."
)
GLOSKOW_TEXT = (
    "ogłasza przetarg pisemny ograniczony na sprzedaż części nieruchomości gruntowej "
    "niezabudowanej (dalej „nieruchomości”), położonej w Głoskowie, oznaczonej jako "
    "działka ew. 241/7 o powierzchni 321m.kw. , dla której Sąd Rejonowy w Piasecznie "
    "prowadzi księgę wieczystą. Cena wywoławcza nieruchomości wynosi: 73.800,00 zł. "
    "Nieruchomości Trzeci przetarg na sprzedaż części nieruchomości gruntowej działka "
    "ew. 539/8 o powierzchni 0,0131 ha oraz dz. ew. 539/10 o powierzchni 1,1395 ha"
)
TRZECI_TITLE = "Trzeci przetarg na sprzedaż części nieruchomości gruntowej działka ew. 539/8 o..."
TRZECI_TEXT = (
    "ogłasza trzeci przetarg pisemny nieograniczony na sprzedaż części nieruchomości "
    "gruntowej niezabudowanej (dalej „nieruchomości”) , położonej w obrębie 3 m. Piaseczno, "
    "oznaczonej jako działka ew. 539/8 o powierzchni 0,0131ha oraz dz. ew. 539/10 o "
    "powierzchni 1,1395ha dla których Sąd Rejonowy w Piasecznie prowadzi księgę wieczystą. "
    "Cena wywoławcza nieruchomości wynosi: 11.808.000,00 zł."
)
CZWARTY_TITLE = "Czwarty przetarg na sprzedaż części nieruchomości gruntowej działka ew. 539/8 o..."
CZWARTY_TEXT = (
    "Ogłasza czwarty przetarg pisemny nieograniczony na sprzedaż położonych w obrębie 3 m. Piaseczno, "
    "części nieruchomości gruntowej niezabudowanej oznaczonej jako działka ew. 539/8 o powierzchni 0,0131ha, "
    "dla której Sąd Rejonowy w Piasecznie prowadzi księgę wieczystą nr WA1I/00003626/5 oraz nieruchomości "
    "gruntowej oznaczonej jako dz. ew. 539/10 o powierzchni 1,1395ha, dla której Sąd Rejonowy prowadzi "
    "księgę wieczystą nr WA1I/00061816/8, zwanych dalej łącznie „nieruchomościami”. "
    "Sprzedaż obu ww działek ewidencyjnych łącznie w jednym przetargu. "
    "Cena wywoławcza obu nieruchomości łącznie wynosi : 11.808.000,00 zł. "
    "Nieruchomości Sprzedaż części nieruchomości w Głoskowie, działka ew. 241/7 o powierzchni 321m.kw."
)


def test_partial_parcel_sale_uses_the_sold_part_area():
    from app.tenders import _sold_area_m2

    assert _sold_area_m2(GLOSKOW_TITLE, GLOSKOW_TEXT) == 321.0
    assert _sold_area_m2(TRZECI_TITLE, TRZECI_TEXT) == 11526.0
    assert _sold_area_m2(CZWARTY_TITLE, CZWARTY_TEXT) == 11526.0
    ambiguous = (
        "ogłasza sprzedaż części działki. Powierzchnia części wymaga sprawdzenia w ogłoszeniu. "
        "Cena wywoławcza nie została podana. "
        "Inna działka ew. 10/1 o powierzchni 0,5000 ha oraz działka ew. 10/2 o powierzchni 0,7000 ha"
    )
    assert _sold_area_m2("Sprzedaż części działki w Głoskowie", ambiguous) is None


def test_partial_sale_discount_above_90_needs_checking(monkeypatch):
    from app.tenders import _with_opportunity

    monkeypatch.setattr(
        "app.tenders._rcn_lookup_impl",
        lambda item: {
            "ready": True,
            "median_per_m2": 300,
            "transactions": 9,
            "label": "mediana RCN",
        },
    )
    result = _with_opportunity(
        {
            "title": GLOSKOW_TITLE,
            "price_total": 73800,
            "area_m2": 11526,
            "partial_sale": True,
            "teryt": "141802_5.0001.241/7",
            "gmina": "Piaseczno",
        }
    )
    assert result["discount_pct"] is None
    assert result["is_opportunity"] is None
    assert result["rcn_note"] == "Cena lub powierzchnia wymaga sprawdzenia w ogłoszeniu"


def test_failed_detail_fetch_is_not_cached(monkeypatch):
    from app.tenders import _cached_detail, _enrich_one, reset_tender_cache

    reset_tender_cache()

    def fail(url):
        raise RuntimeError("pusta odpowiedź")

    monkeypatch.setattr("app.tenders._http_get", fail)
    monkeypatch.setattr("app.tenders.wait_for_host", lambda url: None)
    item = {
        "title": CZWARTY_TITLE,
        "url": "https://piaseczno.eu/czwarty-przetarg-test",
        "price_total": None,
        "area_m2": None,
    }
    enriched = _enrich_one(item)
    assert enriched["price_total"] is None
    assert enriched["area_m2"] is None
    assert _cached_detail(item["url"]) is None
    reset_tender_cache()

