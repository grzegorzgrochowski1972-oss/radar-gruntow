import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db, upsert_parcel
from app.listings import (
    BLOCKED_FETCH_MESSAGE,
    NO_RCN_LOCATION,
    ListingUrlError,
    classify_seller,
    compare_listing_to_rcn,
    extract_area_m2,
    extract_price_pln,
    extract_teryt,
    parse_listing_html,
    parse_listing_text,
    parse_listings,
    validate_listing_url,
)
from app.main import app

WKT = "POLYGON((500000 400000,500010 400000,500010 400010,500000 400010,500000 400000))"


def test_polish_price_formats():
    assert extract_price_pln("Cena 120 000 zł") == 120000
    assert extract_price_pln("Cena 120 tys. zł") == 120000
    assert extract_price_pln("Do negocjacji 85 500 PLN") == 85500
    assert extract_price_pln("Kwota 120.000 zł, stawka 80 zł/m²") == 120000
    assert extract_price_pln("Brak kwoty, tylko opis działki") is None


def test_polish_area_formats_convert_to_m2():
    assert extract_area_m2("Powierzchnia 1 500 m²") == 1500
    assert extract_area_m2("Działka 15 arów") == 1500
    assert extract_area_m2("Areał 15 a") == 1500
    assert extract_area_m2("Teren 0,15 ha") == 1500
    assert extract_area_m2("Teren 1,5 ha") == 15000
    assert extract_area_m2("Bez podanej powierzchni") is None


def test_teryt_and_listing_fields_are_extracted_without_invention():
    text = (
        "Działka budowlana od właściciela\n"
        "Cena 120 tys. zł\n"
        "Powierzchnia 15 arów\n"
        "Lokalizacja: Grójec, gmina Grójec, powiat grójecki\n"
        "TERYT 140605_5.0041.26\n"
        "https://www.olx.pl/d/oferta/dzialka-test-ID.html\n"
        "Sprzedam bez pośredników, brak prowizji."
    )
    parsed = parse_listing_text(text)
    assert parsed["price_pln"] == 120000
    assert parsed["area_m2"] == 1500
    assert parsed["price_per_m2"] == 80
    assert parsed["teryt"] == "140605_5.0041.26"
    assert extract_teryt("brak numeru") is None
    assert parsed["gmina"] == "Grójec"
    assert parsed["powiat"]
    assert "olx.pl" in parsed["source_url"]
    assert parsed["seller_type"] == "prywatne"


def test_private_vs_agency_classification():
    private = classify_seller("Sprzedam bezpośrednio, osoba prywatna, bez pośredników, ogłoszenie prywatne.")
    assert private["seller_type"] == "prywatne"
    assert "od właściciela" in classify_seller("Sprzedam od właściciela")["private_signals"] or private["private_signals"]
    assert "prywatn" in private["seller_explanation"].lower() or "prywatnej" in private["seller_explanation"]

    agency = classify_seller(
        "Biuro nieruchomości. Pośrednik, prowizja 2%. Nr oferty 445. Licencja. "
        "Umowa na wyłączność. Zapraszamy do kontaktu z naszym biurem."
    )
    assert agency["seller_type"] == "biuro"
    assert agency["agency_signals"]
    assert "biuro" in agency["seller_explanation"].lower()

    mixed = classify_seller("Oferta od właściciela, ale obsługuje ją agencja i jest prowizja.")
    assert mixed["seller_type"] == "do_potwierdzenia"

    unknown = classify_seller("Działka 1500 m2 w Grójcu.")
    assert unknown["seller_type"] == "do_potwierdzenia"


def test_alert_body_with_several_offers_is_split():
    text = """
Nowe ogłoszenia prywatne

Działka budowlana Grójec
70 000 zł
1000 m²
od właściciela
https://www.olx.pl/d/oferta/pierwsza-ID.html

Działka rolna Pniewy
120 000 zł
2000 m²
biuro nieruchomości, nr oferty 12
https://www.otodom.pl/pl/oferta/druga-ID.html
"""
    items = parse_listings(text)
    assert len(items) == 2
    assert items[0]["price_pln"] == 70000
    assert items[0]["seller_type"] == "prywatne"
    assert items[1]["seller_type"] == "biuro"
    assert items[1]["area_m2"] == 2000


def test_html_opengraph_and_json_ld_are_parsed():
    html = """
    <html><head>
      <meta property="og:title" content="Działka od właściciela w Grójcu" />
      <meta property="og:description" content="Cena 90 000 zł, 12 arów, bez pośredników" />
      <script type="application/ld+json">
        {"@type": "Product", "name": "Działka od właściciela w Grójcu",
         "offers": {"@type": "Offer", "price": "90000", "priceCurrency": "PLN"}}
      </script>
    </head><body>Ogłoszenie prywatne</body></html>
    """
    parsed = parse_listing_html(html, source_url="https://www.olx.pl/d/oferta/x.html")
    assert parsed["price_pln"] == 90000
    assert parsed["area_m2"] == 1200
    assert parsed["seller_type"] == "prywatne"
    assert parsed["source_url"].startswith("https://www.olx.pl/")


def test_ssrf_url_validation_blocks_local_and_private_hosts():
    blocked = [
        "file:///etc/passwd",
        "ftp://example.com/oferta",
        "http://localhost/oferta",
        "http://127.0.0.1/oferta",
        "http://127.0.0.1:80/oferta",
        "https://[::1]/oferta",
        "http://192.168.0.10/oferta",
        "http://10.0.0.5/oferta",
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0/",
        "http://example.com:8080/oferta",
        "http://user:pass@example.com/oferta",
    ]
    for url in blocked:
        with pytest.raises(ListingUrlError):
            validate_listing_url(url)

    with pytest.raises(ListingUrlError):
        validate_listing_url("http://metadata.google.internal/")


def test_ssrf_allows_public_http_host(monkeypatch):
    def fake_getaddrinfo(host, port, type=0):
        assert host == "example.com"
        return [(None, None, None, None, ("93.184.216.34", port))]

    monkeypatch.setattr("app.listings.socket.getaddrinfo", fake_getaddrinfo)
    assert validate_listing_url("https://example.com/dzialka") == "https://example.com/dzialka"


def test_ssrf_blocks_hostname_that_resolves_privately(monkeypatch):
    def fake_getaddrinfo(host, port, type=0):
        return [(None, None, None, None, ("127.0.0.1", port))]

    monkeypatch.setattr("app.listings.socket.getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ListingUrlError):
        validate_listing_url("https://evil.example/oferta")


def test_rcn_comparison_with_teryt_uses_parcel_median_only_when_ready():
    listing = {
        "price_pln": 70000,
        "area_m2": 1000,
        "price_per_m2": 70,
        "teryt": "149901_5.0001.26",
    }
    ready = compare_listing_to_rcn(
        listing,
        parcel_report={
            "valuation": {"ready": True, "n": 3, "median_per_m2": 100},
        },
    )
    assert ready["comparable"] is True
    assert ready["rcn_median_per_m2"] == 100
    assert ready["discount_pct"] == 30
    assert ready["is_opportunity"] is True
    assert ready["rcn_scope"] == "parcel"

    thin = compare_listing_to_rcn(
        listing,
        parcel_report={"valuation": {"ready": False, "n": 2, "median_per_m2": 100}},
    )
    assert thin["comparable"] is False
    assert thin["rcn_median_per_m2"] is None
    assert thin["discount_pct"] is None
    assert thin["is_opportunity"] is False

    missing = compare_listing_to_rcn(listing, parcel_report=None)
    assert missing["comparable"] is False
    assert missing["rcn_median_per_m2"] is None
    assert "nie ma jeszcze w bazie" in missing["rcn_note"]


def test_rcn_comparison_without_teryt_needs_real_saved_medians():
    listing = {
        "price_pln": 70000,
        "area_m2": 1000,
        "gmina": "Grójec",
        "location_text": "Grójec",
    }
    empty = compare_listing_to_rcn(listing, location_rows=[])
    assert empty["comparable"] is False
    assert empty["rcn_median_per_m2"] is None
    assert empty["rcn_note"] == NO_RCN_LOCATION

    compared = compare_listing_to_rcn(
        listing,
        location_rows=[
            {"rcn_median_per_m2": 80},
            {"rcn_median_per_m2": 100},
            {"rcn_median_per_m2": 120},
        ],
    )
    assert compared["comparable"] is True
    assert compared["rcn_median_per_m2"] == 100
    assert compared["discount_pct"] == 30
    assert compared["is_opportunity"] is True
    assert compared["rcn_scope"] == "location"
    assert compared["rcn_sample_size"] == 3


@pytest.fixture
def client():
    try:
        init_db()
    except Exception as exc:
        pytest.skip(f"brak bazy: {exc}")
    _wipe_listing_rows()
    test_client = TestClient(app)
    yield test_client
    _wipe_listing_rows()


def test_evaluate_endpoint_parses_pasted_private_listing(client):
    _seed_parcel("149901_5.0001.26", commune="Grójec", county="powiat grójecki", median=100)
    response = client.post(
        "/api/listings/evaluate",
        json={
            "text": (
                "Działka budowlana od właściciela\n"
                "Cena 70 000 zł\n"
                "Powierzchnia 1000 m²\n"
                "gmina Grójec, powiat grójecki\n"
                "TERYT 149901_5.0001.26\n"
                "Ogłoszenie prywatne, bez pośredników."
            )
        },
    )
    assert response.status_code == 200, response.text
    item = response.json()["item"]
    assert item["seller_type"] == "prywatne"
    assert item["seller_badge"] == "Prywatne"
    assert item["price_pln"] == 70000
    assert item["area_m2"] == 1000
    assert item["price_per_m2"] == 70
    assert item["teryt"] == "149901_5.0001.26"
    assert item["rcn_median_per_m2"] == 100
    assert item["discount_pct"] == 30
    assert item["is_opportunity"] is True


def test_evaluate_without_teryt_uses_saved_gmina_medians_or_says_missing(client):
    _seed_parcel("TEST_GMINA_A", commune="Grójec", county="powiat grójecki", median=80)
    _seed_parcel("TEST_GMINA_B", commune="Grójec", county="powiat grójecki", median=120)
    found = client.post(
        "/api/listings/evaluate",
        json={
            "text": (
                "Działka 1000 m² za 70 000 zł. Gmina Grójec. "
                "Osoba prywatna, bez pośredników."
            )
        },
    )
    assert found.status_code == 200, found.text
    item = found.json()["item"]
    assert item["teryt"] is None
    assert item["comparable"] is True
    assert item["rcn_median_per_m2"] == 100
    assert item["is_opportunity"] is True

    missing = client.post(
        "/api/listings/evaluate",
        json={"text": "Działka 1000 m² za 70 000 zł. Gmina NieznanaWieś. Osoba prywatna."},
    )
    assert missing.status_code == 200
    empty = missing.json()["item"]
    assert empty["comparable"] is False
    assert empty["rcn_median_per_m2"] is None
    assert empty["rcn_note"] == NO_RCN_LOCATION


def test_blocked_url_asks_to_paste_text(client, monkeypatch):
    def boom(url, http=None):
        from app.listings import ListingFetchError

        raise ListingFetchError(BLOCKED_FETCH_MESSAGE, blocked=True, status_code=403)

    monkeypatch.setattr("app.main.fetch_listing_page", boom)
    monkeypatch.setattr(
        "app.listings.socket.getaddrinfo",
        lambda host, port, type=0: [(None, None, None, None, ("93.184.216.34", port))],
    )
    response = client.post("/api/listings/evaluate", json={"url": "https://www.olx.pl/d/oferta/x.html"})
    assert response.status_code == 422
    assert "Wklej treść" in response.json()["detail"]
    assert "zgadywania" in response.json()["detail"]


def test_ssrf_is_rejected_by_evaluate_endpoint(client):
    response = client.post("/api/listings/evaluate", json={"url": "http://127.0.0.1/secret"})
    assert response.status_code == 400
    assert "prywatną" in response.json()["detail"] or "lokalną" in response.json()["detail"] or "lokalny" in response.json()["detail"]


def test_inbound_alert_parses_and_stores_listings(client):
    rejected = client.post("/api/listings/inbound", json={})
    assert rejected.status_code == 400

    response = client.post(
        "/api/listings/inbound",
        json={
            "subject": "Nowe ogłoszenia prywatne",
            "source": "olx-alert",
            "text": (
                "Działka budowlana od właściciela\n"
                "Cena 70 000 zł\n"
                "Powierzchnia 10 arów\n"
                "gmina Grójec\n"
                "Ogłoszenie prywatne, bez pośredników.\n"
                "https://www.olx.pl/d/oferta/test-inbound-ID.html"
            ),
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["saved"] == 1
    item = body["items"][0]
    assert item["price_pln"] == 70000
    assert item["area_m2"] == 1000
    assert item["seller_type"] == "prywatne"
    assert item["id"]

    listed = client.get("/api/listings", params={"only_private": "false"})
    assert listed.status_code == 200
    ids = {row["id"] for row in listed.json()["items"]}
    assert item["id"] in ids


def test_list_filtering_private_and_opportunities(client):
    private = client.post(
        "/api/listings",
        json={
            "title": "TEST_PRIVATE okazja",
            "price_pln": 70000,
            "area_m2": 1000,
            "location_text": "Grójec",
            "seller_type": "prywatne",
            "seller_signals": "od właściciela",
            "raw_excerpt": "TEST_PRIVATE",
        },
    )
    agency = client.post(
        "/api/listings",
        json={
            "title": "TEST_AGENCY biuro",
            "price_pln": 150000,
            "area_m2": 1000,
            "location_text": "Grójec",
            "seller_type": "biuro",
            "seller_signals": "biuro nieruchomości, nr oferty",
            "raw_excerpt": "TEST_AGENCY",
        },
    )
    assert private.status_code == 200, private.text
    assert agency.status_code == 200, agency.text

    with connect() as conn:
        conn.execute(
            """
            UPDATE private_listings
            SET is_opportunity = TRUE, discount_pct = 30, rcn_median_per_m2 = 100
            WHERE title = 'TEST_PRIVATE okazja'
            """
        )
        conn.commit()

    only_private = client.get("/api/listings", params={"only_private": "true", "only_opportunities": "false"})
    assert only_private.status_code == 200
    titles = {row["title"] for row in only_private.json()["items"]}
    assert "TEST_PRIVATE okazja" in titles
    assert "TEST_AGENCY biuro" not in titles

    only_deals = client.get("/api/listings", params={"only_private": "false", "only_opportunities": "true"})
    deal_titles = {row["title"] for row in only_deals.json()["items"]}
    assert "TEST_PRIVATE okazja" in deal_titles
    assert "TEST_AGENCY biuro" not in deal_titles

    both_off = client.get("/api/listings", params={"only_private": "false", "only_opportunities": "false"})
    all_titles = {row["title"] for row in both_off.json()["items"]}
    assert "TEST_PRIVATE okazja" in all_titles
    assert "TEST_AGENCY biuro" in all_titles

    deleted = client.delete(f"/api/listings/{agency.json()['id']}")
    assert deleted.status_code == 200
    leftover = client.get("/api/listings", params={"only_private": "false"})
    leftover_titles = {row["title"] for row in leftover.json()["items"]}
    assert "TEST_AGENCY biuro" not in leftover_titles


def _seed_parcel(teryt, *, commune, county, median):
    upsert_parcel(
        {
            "teryt": teryt,
            "voivodeship": "mazowieckie",
            "county": county,
            "commune": commune,
            "precinct": "Test",
            "parcel_number": "26",
            "area_m2": 1000,
            "has_mpzp": False,
            "has_protected_soil": False,
            "direct_public_road_access": True,
            "neighbors_100m": 1,
            "rcn_median_per_m2": median,
        },
        {
            "teryt": teryt,
            "commune": commune,
            "county": county,
            "valuation": {
                "ready": True,
                "n": 3,
                "median_per_m2": median,
                "area_m2_used": 1000,
            },
            "area": {"ewid_m2": 1000},
        },
        WKT,
    )


def _wipe_listing_rows():
    with connect() as conn:
        conn.execute("DELETE FROM private_listings WHERE title LIKE 'TEST_%' OR raw_excerpt LIKE 'TEST_%' OR source_url LIKE '%test-inbound%' OR title ILIKE '%właściciela%' OR title ILIKE '%Grójcu%' OR raw_excerpt ILIKE '%olx-alert%' OR raw_excerpt ILIKE '%od właściciela%'")
        conn.execute("DELETE FROM parcels WHERE teryt LIKE 'TEST_%' OR teryt LIKE '149901_%'")
        conn.commit()
