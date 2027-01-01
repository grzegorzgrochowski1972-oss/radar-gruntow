"""Raport PDF: czcionki z polskimi znakami, zawijanie, treść i format liczb."""

from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader

from app.analyze import _trust_cadastral_area
from app.parcel_pdf import (
    build_parcel_pdf,
    font_covers_polish,
    registered_pdf_fonts,
)
from app.parsers import cadastral_area_consistent, parse_kieg_html
from app.valuation import DISCLAIMER

POLISH = "ąęśćźżłóńĄĘŚĆŹŻŁÓŃ"


def _extract(pdf_bytes: bytes) -> str:
    reader = PdfReader(BytesIO(pdf_bytes))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _sample_report(**overrides) -> dict:
    report = {
        "teryt": "140605_5.0041.26",
        "commune": "Grójec",
        "county": "powiat grójecki",
        "voivodeship": "mazowieckie",
        "precinct": "Zakrzewska Wola",
        "parcel_number": "26",
        "analyzed_at": "2026-12-30T16:45:29.519876+00:00",
        "geoportal_url": "https://mapy.geoportal.gov.pl/imap/Imgp_2.html?identifyParcel=140605_5.0041.26",
        "area": {"ewid_m2": 12300, "geom_m2": 12122.5},
        "shape": {
            "compactness": 0.296,
            "compactness_label": "kształt wydłużony",
            "min_width_m": 38.0,
            "max_length_m": 323.6,
        },
        "soil": {
            "raw": "RV,RIVb,Br/RV",
            "classes": ["V", "IVB", "VI", "IVA"],
            "has_protected_soil_1_3": False,
        },
        "mpzp": {
            "has_mpzp": True,
            "symbol": "41-1MNR, 41-1KDD",
            "note": "MPZP obejmuje część działki.",
            "zones": [
                {
                    "code": "41-1MNR",
                    "description": "Tereny zabudowy mieszkaniowej jednorodzinnej rezydencjonalnej",
                    "area_m2": 5223.1,
                    "pct": 43.1,
                }
            ],
        },
        "plan_ogolny": {
            "in_ouz": True,
            "ouz_m2": 1652.2,
            "ouz_pct": 13.6,
            "note": "OUZ obejmuje fragment działki.",
        },
        "zoning": {
            "available": True,
            "building_m2": 5223.1,
            "agricultural_m2": 6723.8,
            "road_m2": 175.5,
            "ouz_m2": 1652.2,
            "ouz_pct": 13.6,
            "in_ouz": True,
            "note": (
                "Działka jest przecięta strefami: budowlana 5 223 m², "
                "rolna/niebudowlana 6 724 m², droga 176 m². "
                "Obszar uzupełnienia zabudowy obejmuje 1 652 m² (13.6%)."
            ),
            "zones": [
                {
                    "code": "41-1MNR",
                    "description": "Tereny zabudowy mieszkaniowej jednorodzinnej rezydencjonalnej",
                    "area_m2": 5223.1,
                    "pct": 43.1,
                },
                {
                    "code": "60SR",
                    "description": "strefa produkcji rolniczej",
                    "area_m2": 6723.8,
                    "pct": 55.5,
                },
                {
                    "code": "41-1KDD",
                    "description": "Tereny dróg publicznych klasy dojazdowej",
                    "area_m2": 175.5,
                    "pct": 1.4,
                },
            ],
            "pog_zones": [
                {"code": "60SR", "description": "strefa produkcji rolniczej", "area_m2": 6723.8, "pct": 55.5},
                {"code": "163SJ", "description": "strefa wielofunkcyjna z zabudową mieszkaniową jednorodzinną", "area_m2": 5223.1, "pct": 43.1},
                {"code": "61SI", "description": "strefa infrastrukturalna", "area_m2": 175.5, "pct": 1.4},
            ],
            "mpzp_zones": [
                {"code": "41-1MNR", "description": "Tereny zabudowy mieszkaniowej jednorodzinnej rezydencjonalnej", "area_m2": 5223.1, "pct": 43.1},
                {"code": "41-1KDD", "description": "Tereny dróg publicznych klasy dojazdowej", "area_m2": 175.5, "pct": 1.4},
            ],
        },
        "road": {
            "direct_public_road_access": True,
            "dist_to_public_road_m": 14,
            "note": "Działka styka się z osią drogi w buforze 15 m.",
        },
        "neighbors": {"count": 8},
        "utilities": {
            "kiut_at_point": False,
            "dist_to_power_m": 0,
            "dist_to_water_m": 0,
            "note": "Dane GESUT z usługi KIUT mają charakter informacyjny i nie są mapą do celów projektowych.",
            "power_note": "Według GESUT przewód elektroenergetyczny przecina działkę albo leży na niej. Źródło: KIUT.",
            "gesut": {
                "available": True,
                "note": "Uzbrojenie odczytano z rysunku warstw KIUT. Widać sieci: elektroenergetyczna, wodociągowa, gazowa.",
                "networks": {
                    "power": {"label": "elektroenergetyczna", "status": "crosses", "distance_m": 0, "attributes": {"summary": "niskie napięcie"}},
                    "water": {"label": "wodociągowa", "status": "crosses", "distance_m": 0, "attributes": {"summary": "średnica 90 mm"}},
                    "gas": {"label": "gazowa", "status": "crosses", "distance_m": 0, "attributes": {"summary": "średnica 25 mm"}},
                    "sewer": {"label": "kanalizacyjna", "status": "nearby", "distance_m": 56.8, "attributes": None},
                    "heat": {"label": "ciepłownicza", "status": "none", "distance_m": None},
                    "telecom": {"label": "telekomunikacyjna", "status": "none", "distance_m": None},
                },
            },
        },
        "flood": {"value": False, "note": "Żaden punkt próbki nie leży w strefie powodzi."},
        "natura": {"value": False, "note": "Brak przecięcia z Natura 2000."},
        "kowr": {"value": False, "note": "Działki nie ma w zasobie KOWR."},
        "valuation": {
            "ready": True,
            "n": 15,
            "median_per_m2": 8.0,
            "p25_per_m2": 5.5,
            "p75_per_m2": 14.2,
            "value_low": 64759,
            "value_high": 355040,
            "value_median": 98400,
            "area_m2_used": 12300,
            "disclaimer": DISCLAIMER,
            "radius_m": 3000,
            "months": 36,
            "comparable_count": 32,
            "spread_note": "Rozrzut stawek jest bardzo duży. Mediana jest wrażliwa na pojedyncze transakcje — patrz na tabelę, nie tylko na jedną liczbę.",
            "deals": [
                {"date": "2026-10-01", "area_m2": 10000, "price_per_m2": 2.5, "distance_m": 168, "in_median": True, "use": "gruntyRolne"},
                {"date": "2025-06-26", "area_m2": 8100, "price_per_m2": 28.4, "distance_m": 1352, "in_median": True},
                {"date": "2024-04-25", "area_m2": 10000, "price_per_m2": 8.0, "distance_m": 1469, "in_median": True},
                {"date": "2025-06-26", "area_m2": 7777, "price_per_m2": 28.4, "distance_m": 1352, "in_median": True, "zone_class": "road"},
            ],
        },
        "zone_rcn": {
            "building": {
                "ready": True,
                "n": 8,
                "median_per_m2": 46.32,
                "p25_per_m2": 30.0,
                "p75_per_m2": 60.0,
                "fallback": "strefa 0,3–3×",
            },
            "agricultural": {
                "ready": True,
                "n": 7,
                "median_per_m2": 7.5,
                "p25_per_m2": 5.0,
                "p75_per_m2": 12.0,
                "fallback": "strefa 0,3–3×",
            },
            "note": "Sklasyfikowano transakcje RCN względem stref.",
        },
        "verdict": {
            "label": "Nadaje się do podziału",
            "reason": (
                "Kształt mieści orientacyjnie 4 działki, jest styk z drogą i nie widać gleby I–III, "
                "strefy zalewowej ani Natury 2000. Punkt środkowy jest w obszarze uzupełnienia zabudowy."
            ),
        },
        "asking": {
            "asking_price_pln": 80000,
            "asking_per_m2": 6.5,
            "discount_pct": 18.7,
            "threshold_pct": 30,
        },
        "sources": [
            {
                "id": "uldk",
                "name": "GUGiK ULDK",
                "status": "ok",
                "detail": "Identyfikator, obręb i geometria działki. ĄĆĘŁŃÓŚŹŻ ąćęłńóśźż.",
            },
            {
                "id": "kieg",
                "name": "KIEG — klasoużytki",
                "status": "ok",
                "detail": "Powierzchnia ewidencyjna z integracji EGiB.",
            },
            {
                "id": "kiut",
                "name": "KIUT / GESUT",
                "status": "ok",
                "detail": "W punkcie środkowym KIUT nie ma przewodu elektroenergetycznego.",
            },
        ],
        "geojson": {
            "type": "Feature",
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [20.9128, 51.9012],
                        [20.9134, 51.8983],
                        [20.9140, 51.8983],
                        [20.9134, 51.9012],
                        [20.9128, 51.9012],
                    ]
                ],
            },
        },
    }
    report.update(overrides)
    return report


def test_registered_font_is_not_helvetica_and_covers_polish():
    regular, bold = registered_pdf_fonts()
    assert regular not in {"Helvetica", "Helvetica-Bold"}
    assert bold not in {"Helvetica", "Helvetica-Bold"}
    assert font_covers_polish(regular)
    assert font_covers_polish(bold)


def test_bundled_font_is_used_when_system_fonts_are_missing(monkeypatch):
    import app.parcel_pdf as pdf

    monkeypatch.setattr(pdf, "_FONTS_READY", False)
    monkeypatch.setattr(pdf, "_FONT", "Helvetica")
    monkeypatch.setattr(pdf, "_FONT_BOLD", "Helvetica-Bold")
    monkeypatch.setattr(
        pdf,
        "_FONT_CANDIDATES",
        (pdf._BUNDLED_REGULAR, Path("/no/such/DejaVuSans.ttf")),
    )
    monkeypatch.setattr(
        pdf,
        "_FONT_BOLD_CANDIDATES",
        (pdf._BUNDLED_BOLD, Path("/no/such/DejaVuSans-Bold.ttf")),
    )
    regular, bold = pdf.registered_pdf_fonts()
    assert regular == "ArSans"
    assert bold == "ArSans-Bold"
    assert pdf.font_covers_polish(regular)
    payload = pdf.build_parcel_pdf(_sample_report())
    text = _extract(payload)
    for char in "ąęśćźżłóń":
        assert char in text
    assert pdf.font_covers_polish(regular)
    pdf._FONTS_READY = False
    pdf._ensure_fonts()


def test_pdf_keeps_polish_letters_disclaimer_and_verdict_reason():
    payload = build_parcel_pdf(_sample_report())
    assert payload.startswith(b"%PDF")
    text = _extract(payload)
    for char in "ąęśćźżłóń":
        assert char in text
    regular, bold = registered_pdf_fonts()
    assert font_covers_polish(regular)
    assert font_covers_polish(bold)
    assert "Zakrzewska Wola" in text
    assert "Nadaje się do podziału" in text
    assert "Kształt mieści orientacyjnie 4 działki" in text
    assert "operat szacunkowy" in text
    assert DISCLAIMER[:40] in text.replace("\n", " ")
    assert "Radar Gruntów" in text
    assert "Ar — Radar gruntów" not in text
    assert "kontakt" in text
    reader = PdfReader(BytesIO(payload))
    assert 2 <= len(reader.pages) <= 5


def test_pdf_does_not_label_partial_ouz_as_whole_parcel():
    text = _extract(build_parcel_pdf(_sample_report()))
    compact = " ".join(text.split())
    assert "13,6" in compact
    assert "1" in compact and "652" in compact
    assert "Obszar uzupełnienia zabudowy" in compact
    assert "cała działka w obszarze uzupełnienia zabudowy" not in compact
    assert "Pozostała część działki jest poza OUZ" in compact or "poza OUZ" in compact
    assert "163SJ" in compact
    assert "61SI" in compact
    assert "plan ogólny" in compact
    assert "MPZP" in compact
    assert "43.1%" not in compact
    assert "13.6%" not in compact
    assert "patrz na tabelę" not in compact
    assert "Najbliższa droga" in compact
    assert "prawdopodobny" in compact
    assert "IVa" in compact
    assert "IVb" in compact
    assert "IVa, IVb" in compact or "V, IVb" in compact
    assert "Szacowana wartość" in compact
    assert "tys. zł" in compact
    assert "typowej (środkowej) stawce z okolicy" in compact
    assert "Typowa (środkowa) stawka: połowa porównanych transakcji była tańsza, połowa droższa." in compact
    assert "stawka oznacza stawkę" not in compact
    assert "Raport wygenerowano" in compact
    assert "Raport złożono" not in compact
    assert "percentyl" not in compact
    assert "Połowa transakcji w okolicy" in compact
    assert "Szczegóły metody" in compact
    assert "Scenariusz ostrożny" not in compact
    assert "nagłówkiem jest szacunek strefowy" not in compact
    assert "Szacunek strefowy (nagłówek)" not in compact
    assert "Dobór porównań" not in compact
    assert "Strefa" in compact
    assert "MPZP obejmuje" in compact
    assert "5 399" in compact or "5399" in compact
    assert "6 724" in compact or "6724" in compact
    assert "6 723" not in compact
    assert "działki o podobnej powierzchni" in compact
    assert "dobór:" not in compact
    assert "Obszar uzupełnienia zabudowy: 1" in compact
    assert "m² leży w obszarze uzupełnienia zabudowy" not in compact
    assert "jak gruntu rolnego" not in compact
    assert "ogólnej mediany" not in compact
    assert "7 777" not in compact and "7777" not in compact
    assert "RV, RIVb, Br/RV" in compact
    assert "Uzbrojenie terenu" in compact
    assert "Uzbrojenie KIUT w punkcie" not in compact
    assert "W punkcie środkowym KIUT nie ma przewodu" not in compact
    assert "Odległość do linii energetycznej OSM" not in compact
    assert "Nie znaleziono: ciepłownicza, telekomunikacyjna" in compact
    assert "56,8" in compact or "57" in compact
    reader = PdfReader(BytesIO(build_parcel_pdf(_sample_report())))
    assert len(reader.pages) <= 5
    last = reader.pages[-1].extract_text() or ""
    assert "Źródła" in last
    assert "Dane mają charakter poglądowy" in last
    risks_pages = [page.extract_text() or "" for page in reader.pages if "Ryzyka i ograniczenia" in (page.extract_text() or "")]
    assert len(risks_pages) == 1
    assert "nie ma linii linia" not in compact
    assert "https://mapy.geoportal.gov.pl/imap/Imgp_2.html?identifyParcel=140605_5.0041.26" not in compact
    assert "części budowlanej i rolnej" in compact
    raw = _extract(build_parcel_pdf(_sample_report()))
    assert "5\u00a0223\u00a0m²" in raw or "5 223 m²" in raw.replace("\u00a0", " ")


def test_pdf_formats_polish_numbers_and_warsaw_dates():
    text = _extract(build_parcel_pdf(_sample_report()))
    compact = text.replace("\u00a0", " ").replace("\n", " ")
    assert "12 300 m²" in compact
    assert "12 122 m²" in compact or "12 123 m²" in compact
    assert "tys. zł" in compact
    assert "Szacowana wartość" in compact or "98 400 zł" in compact
    assert "3 000" in compact or "3000" not in compact
    assert "8,00 zł/m²" in compact
    assert "46,32 zł/m²" in compact
    assert "7,50 zł/m²" in compact
    assert "80 000 zł" in compact
    assert "30 grudnia 2026" in compact
    assert "17:45" in compact  # 16:45 UTC = 17:45 Europe/Warsaw in winter


def test_pdf_reads_verdict_reason_when_detail_is_missing():
    report = _sample_report(
        verdict={"label": "wymaga sprawdzenia", "reason": "Brakuje potwierdzenia dojazdu z drogi publicznej."}
    )
    text = _extract(build_parcel_pdf(report))
    assert "Brakuje potwierdzenia dojazdu z drogi publicznej." in text


def test_kieg_parser_prefers_parcel_area_and_matching_teryt():
    html = """
    <div>Identyfikator działki 140605_5.0041.25
    Pole pow. w ewidencji gruntów (ha) 0.8120 Grupa rejestrowa 7
    Oznaczenie użytku Oznaczenie konturu RV
    Data publikacji danych 2026-12-16</div>
    <div>Identyfikator działki 140605_5.0041.26
    Pole pow. w ewidencji gruntów (ha) 1.2300 Grupa rejestrowa 7
    Oznaczenie użytku Oznaczenie konturu RV,RIVa
    Data publikacji danych 2026-12-16</div>
    """
    parsed = parse_kieg_html(html, teryt="140605_5.0041.26")
    assert parsed["area_m2"] == 12300
    assert parsed["teryt"] == "140605_5.0041.26"
    first_only = parse_kieg_html(html)
    assert first_only["area_m2"] == 8120


def test_cadastral_area_far_from_geometry_is_rejected():
    assert cadastral_area_consistent(12300, 12122.5) is True
    assert cadastral_area_consistent(8120, 12122.5) is False
    trusted = _trust_cadastral_area({"area_m2": 8120, "area_ha": 0.812}, 12122.5)
    assert trusted["area_m2"] is None
    assert trusted["area_rejected"] is True
    kept = _trust_cadastral_area({"area_m2": 12300, "area_ha": 1.23}, 12122.5)
    assert kept["area_m2"] == 12300


def test_rcn_fetch_reads_every_page_until_the_service_ends():
    from app.services import fetch_rcn_with_meta

    class _Resp:
        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            return None

    pages = {
        "start": (
            '<wfs:FeatureCollection numberMatched="3" next="https://example.test/page2">'
            "<wfs:member><ms:TRAN_CENA_BRUTTO>1000</ms:TRAN_CENA_BRUTTO>"
            "<ms:TRAN_LOKALNY_ID_IIP>a</ms:TRAN_LOKALNY_ID_IIP></wfs:member>"
            "</wfs:FeatureCollection>"
        ),
        "https://example.test/page2": (
            '<wfs:FeatureCollection numberMatched="3">'
            "<wfs:member><ms:TRAN_CENA_BRUTTO>2000</ms:TRAN_CENA_BRUTTO>"
            "<ms:TRAN_LOKALNY_ID_IIP>b</ms:TRAN_LOKALNY_ID_IIP></wfs:member>"
            "</wfs:FeatureCollection>"
        ),
    }

    class _Http:
        def get(self, url, timeout=45):
            if "page2" in url:
                return _Resp(pages["https://example.test/page2"])
            return _Resp(pages["start"])

    class _Geom:
        bounds = (0, 0, 10, 10)

    features, error, meta = fetch_rcn_with_meta(_Http(), _Geom())
    assert error is None
    assert len(features) == 2
    assert meta["pages"] == 2
    assert meta["matched"] == 3
    assert meta["capped"] is True


def test_pdf_generation_timestamp_uses_warsaw_month_name():
    generated = datetime(2026, 12, 30, 17, 11, tzinfo=timezone.utc)
    from app.parcel_pdf import _format_dt

    assert _format_dt(generated) == "30 grudnia 2026, 18:11"
