"""Testy logiki, która nie może zgadywać danych."""

import json
from datetime import date, datetime, timedelta, timezone

import httpx
from shapely.geometry import LineString, Polygon, box

from app.flip import (
    estimate_subdivision,
    flip_account,
    flip_gate_reason,
    parcel_verdict,
    refresh_verdict_wording,
    subscriber_area_matches,
)
from app.geometry import assess_vectors, shape_metrics
from app.tenders import harmonogram_pdf_url, parse_bip_land_sales, parse_kowr_schedule
from app.services import osm_xml_to_payload
from app.parsers import (
    interpret_mpzp,
    interpret_plan_gml,
    parse_kieg_html,
    parse_rcn_feature_collection,
    parse_soil_contours,
    parse_uldk,
    rcn_area_to_m2,
)
from app.telegram import TelegramClient, TelegramError, opportunity_message, start_payload
from app.trial import days_left_phrase, trial_status
from app.valuation import (
    asking_context,
    build_valuation,
    compare_asking_price,
    group_transactions,
    meets_discount_threshold,
    quantile,
)


def test_square_compactness_and_width():
    metrics = shape_metrics(box(0, 0, 100, 100))
    assert metrics["area_m2"] == 10000
    assert 0.78 <= metrics["compactness"] <= 0.79
    assert metrics["min_width_m"] == 100


def test_long_rectangle_is_flagged_as_narrow_strip():
    metrics = shape_metrics(box(0, 0, 40, 320))
    assert metrics["min_width_m"] == 40
    assert metrics["compactness"] < 0.4
    assert "rząd" in metrics["width_label"] or "szerokość" in metrics["width_label"]


def test_road_touch_uses_15m_and_ignores_private_track():
    parcel = box(0, 0, 100, 40)
    roads = [
        {"geom": LineString([(0, -10), (100, -10)]), "highway": "residential", "name": "Polna", "access": None},
        {"geom": LineString([(0, 50), (20, 50)]), "highway": "track", "name": None, "access": None},
        {"geom": LineString([(200, 0), (200, 40)]), "highway": "service", "name": None, "access": "private"},
    ]
    building_near = box(110, 0, 130, 20)
    building_far = box(400, 0, 420, 20)
    result = assess_vectors(parcel, roads, [building_near, building_far], [LineString([(0, 500), (10, 500)])])
    assert result["direct_public_road_access"] is True
    assert result["dist_to_public_road_m"] == 10
    assert result["nearest_public_road"]["name"] == "Polna"
    assert result["neighbors_with_buildings_100m"] == 1
    assert result["dist_to_power_m"] == 460


def test_uldk_id_and_name_search():
    text = (
        "0\n"
        "140605_5.0041.26|26|Zakrzewska Wola|Grójec|powiat grójecki|mazowieckie|"
        "SRID=2180;POLYGON((0 0,1 0,1 1,0 1,0 0))\n"
    )
    parsed = parse_uldk(text, counted=False)
    assert parsed["ok"]
    assert parsed["rows"][0][0] == "140605_5.0041.26"
    assert parsed["rows"][0][-1].endswith("POLYGON((0 0,1 0,1 1,0 1,0 0))")
    multi = parse_uldk(
        "2\n140605_5.0041.26|26|Zakrzewska Wola|Grójec|powiat grójecki\n"
        "142513_2.0013.26|26|Zakrzewska Wola|Zakrzew|powiat rawski\n",
        counted=True,
    )
    assert len(multi["rows"]) == 2
    missing = parse_uldk("-1 brak wyników\n", counted=False)
    assert not missing["ok"]


class _UldkResponse:
    def __init__(self, text: str):
        self.text = text
        self.status_code = 200
        self.encoding = "utf-8"

    def raise_for_status(self):
        return None


class _UldkClient:
    def __init__(self, answers: dict[str, str]):
        self.answers = answers
        self.queries = []

    def get(self, url, params=None, timeout=None):
        query = (params or {}).get("id")
        self.queries.append(query)
        if query not in self.answers:
            return _UldkResponse("-1 brak wyników\n")
        return _UldkResponse(self.answers[query])


def test_named_search_queries_obreb_and_filters_gmina():
    from app.services import fetch_parcel

    leg = (
        "3\n"
        "141802_5.0014.325|325|Łęg|Konstancin-Jeziorna|powiat piaseczyński\n"
        "140101_2.0001.325|325|Łęg|Inna|powiat testowy\n"
        "140102_2.0002.325|325|Łęg|Druga|powiat testowy\n"
    )
    gorki = (
        "2\n"
        "140607_5.0014.80|80|Górki|Mogielnica|powiat grójecki\n"
        "140608_5.0001.80|80|Górki|Inna|powiat grójecki\n"
    )
    lugowice = "1\n140607_5.0022.237|237|Ługowice|Mogielnica - obszar wiejski|powiat grójecki\n"
    full = (
        "0\n"
        "141802_5.0014.325|325|Łęg|Konstancin-Jeziorna|powiat piaseczyński|mazowieckie|"
        "SRID=2180;POLYGON((0 0,1 0,1 1,0 1,0 0))\n"
    )
    client = _UldkClient(
        {
            "Łęg 325": leg,
            "Górki 80": gorki,
            "Ługowice 237": lugowice,
            "141802_5.0014.325": full,
            "140607_5.0014.80": full.replace("141802_5.0014.325", "140607_5.0014.80"),
            "140607_5.0022.237": full.replace("141802_5.0014.325", "140607_5.0022.237"),
        }
    )
    leg_hit = fetch_parcel(client, query="Konstancin-Jeziorna Łęg 325", lon=None, lat=None)
    assert leg_hit["parcel"]["teryt"] == "141802_5.0014.325"
    assert "Łęg 325" in client.queries
    gorki_hit = fetch_parcel(client, query="Mogielnica Górki 80", lon=None, lat=None)
    assert gorki_hit["parcel"]["teryt"] == "140607_5.0014.80"
    lug_hit = fetch_parcel(client, query="Mogielnica Ługowice 237", lon=None, lat=None)
    assert lug_hit["parcel"]["teryt"] == "140607_5.0022.237"

    ambiguous = fetch_parcel(client, query="Łęg 325", lon=None, lat=None)
    assert "candidates" in ambiguous
    assert len(ambiguous["candidates"]) == 3


def test_grojec_soil_has_no_protected_class():
    raw = "RV,RIVb,Br/RV,RVI,W/RIVb,W/RV,W/RIVa,RIVa"
    soil = parse_soil_contours(raw)
    assert soil["has_protected_soil_1_3"] is False
    assert "IIIA" not in soil["classes"]
    assert set(soil["classes"]) >= {"IVA", "IVB", "V", "VI"}
    protected = parse_soil_contours("RIIIa,RV")
    assert protected["has_protected_soil_1_3"] is True


def test_kieg_html_area_and_contour():
    html = (
        "<div>Identyfikator działki 140605_5.0041.26 Województwo mazowieckie "
        "Powiat powiat grójecki Nazwa gminy GRÓJEC - OBSZAR WIEJSKI "
        "Nazwa obrębu ZAKRZEWSKA WOLA Numer działki 26 "
        "Pole pow. w ewidencji gruntów (ha) 1.2300 Grupa rejestrowa 7 "
        "Oznaczenie użytku Oznaczenie konturu RV,RIVa "
        "Data publikacji danych 2026-12-16</div>"
    )
    parsed = parse_kieg_html(html)
    assert parsed["area_ha"] == 1.23
    assert parsed["area_m2"] == 12300
    assert parsed["registry_group"] == "7"
    assert parsed["has_protected_soil_1_3"] is False


def test_mpzp_absence_is_not_an_error_and_empty_plan_is_unknown():
    mpzp = interpret_mpzp("Grójec: brak wyniku dla wskazanego obszaru")
    assert mpzp["has_mpzp"] is False
    plan = interpret_plan_gml(
        "<msGMLOutput></msGMLOutput>",
        "<msGMLOutput></msGMLOutput>",
    )
    assert plan["in_ouz"] is None
    assert plan["status"] == "brak_danych"
    assert "nie sprawdzono" in plan["note"].lower()
    assert "warunki zabudowy" in plan["note"]


def test_rcn_axis_swap_and_hectare_unit():
    assert rcn_area_to_m2(0.92) == 9200
    assert rcn_area_to_m2(14800) == 14800
    xml = """
    <wfs:FeatureCollection numberReturned="1">
      <wfs:member>
        <ms:dzialki>
          <gml:posList>449521.67 631378.24 449500 631400 449480 631360 449521.67 631378.24</gml:posList>
          <ms:TRAN_CENA_BRUTTO>107000</ms:TRAN_CENA_BRUTTO>
          <ms:TRAN_LOKALNY_ID_IIP>abc</ms:TRAN_LOKALNY_ID_IIP>
          <ms:TRAN_RODZAJ_TRANS>wolnyRynek</ms:TRAN_RODZAJ_TRANS>
          <ms:NIER_RODZAJ>nieruchomoscGruntowaNiezabudowana</ms:NIER_RODZAJ>
          <ms:NIER_UDZIAL>1/1</ms:NIER_UDZIAL>
          <ms:NIER_POW_GRUNTU>0.92</ms:NIER_POW_GRUNTU>
          <ms:DZI_POW_EWID>0.92</ms:DZI_POW_EWID>
          <ms:DZI_ID_DZIALKI>140605_5.0041.43</ms:DZI_ID_DZIALKI>
          <ms:DZI_SPOSOB_UZYT>gruntyRolne</ms:DZI_SPOSOB_UZYT>
          <ms:DOK_DATA><gml:timePosition>2025-06-01</gml:timePosition></ms:DOK_DATA>
        </ms:dzialki>
      </wfs:member>
    </wfs:FeatureCollection>
    """
    features, _ = parse_rcn_feature_collection(xml)
    assert len(features) == 1
    assert features[0]["area_m2"] == 9200
    xs = [coord[0] for coord in features[0]["geom"].exterior.coords]
    assert min(xs) > 631000
    assert max(xs) < 632000


def test_valuation_excludes_old_built_and_shares_and_needs_three():
    parcel = box(631600, 449800, 631640, 450100)
    deals_in = [
        _deal("a", "2025-05-01", 120000, 10000, "nieruchomoscGruntowaNiezabudowana", "1/1", 100, parcel),
        _deal("b", "2024-08-01", 80000, 8000, "nieruchomoscGruntowaNiezabudowana", "1/1", 400, parcel),
        _deal("c", "2026-01-15", 200000, 10000, "nieruchomoscGruntowaNiezabudowana", "1/1", 800, parcel),
        _deal("old", "2019-01-01", 50000, 10000, "nieruchomoscGruntowaNiezabudowana", "1/1", 100, parcel),
        _deal("built", "2025-05-01", 900000, 2000, "nieruchomoscGruntowaZabudowana", "1/1", 150, parcel),
        _deal("share", "2025-05-01", 40000, 5000, "nieruchomoscGruntowaNiezabudowana", "3/14", 200, parcel),
        _deal("far", "2025-05-01", 90000, 9000, "nieruchomoscGruntowaNiezabudowana", "1/1", 5000, parcel),
    ]
    grouped = group_transactions(deals_in, parcel, 3000)
    assert all(item["transaction_id"] != "far" for item in grouped)
    report = build_valuation(
        grouped,
        area_m2=12300,
        area_source="test",
        today=date(2026, 12, 16),
        months=36,
        radius_m=3000,
    )
    assert report["ready"] is True
    assert report["n"] == 3
    assert report["median_per_m2"] == 12
    assert quantile([10, 20, 30, 40], 0.5) == 25
    assert report["value_median"] == round(12 * 12300)
    assert any(item["transaction_id"] == "built" and not item["in_median"] for item in report["deals"])


def test_asking_price_discount_needs_ready_valuation_and_thirty_percent():
    parcel = box(0, 0, 10, 10)
    thin = group_transactions(
        [
            _deal("a", "2026-01-01", 10000, 1000, "nieruchomoscGruntowaNiezabudowana", "1/1", 10, parcel),
            _deal("b", "2026-02-01", 30000, 1000, "nieruchomoscGruntowaNiezabudowana", "1/1", 20, parcel),
        ],
        parcel,
        3000,
    )
    not_ready = build_valuation(thin, area_m2=1000, area_source="test", today=date(2026, 12, 16))
    context = asking_context({"valuation": not_ready, "area": {"ewid_m2": 1000}})
    assert not_ready["ready"] is False
    assert context["median_per_m2"] is None
    blocked = compare_asking_price(
        1000,
        area_m2=context["area_m2"],
        median_per_m2=context["median_per_m2"],
        valuation_ready=context["valuation_ready"],
    )
    assert blocked["comparable"] is False
    assert blocked["discount_pct"] is None
    assert blocked["meets_threshold"] is None
    assert blocked["rcn_median_per_m2"] is None
    assert "3" in blocked["reason"]

    ready = build_valuation(
        group_transactions(
            [
                _deal("a", "2025-05-01", 120000, 10000, "nieruchomoscGruntowaNiezabudowana", "1/1", 100, parcel),
                _deal("b", "2024-08-01", 80000, 8000, "nieruchomoscGruntowaNiezabudowana", "1/1", 400, parcel),
                _deal("c", "2026-01-15", 200000, 10000, "nieruchomoscGruntowaNiezabudowana", "1/1", 800, parcel),
            ],
            parcel,
            3000,
        ),
        area_m2=12300,
        area_source="test",
        today=date(2026, 12, 16),
    )
    assert ready["ready"] is True
    assert ready["median_per_m2"] == 12
    # 8,40 zł/m² to dokładnie 30% poniżej mediany 12 zł/m².
    exact = compare_asking_price(
        103320,
        area_m2=ready["area_m2_used"],
        median_per_m2=ready["median_per_m2"],
        valuation_ready=ready["ready"],
    )
    assert exact["comparable"] is True
    assert exact["asking_per_m2"] == 8.4
    assert exact["rcn_median_per_m2"] == 12
    assert exact["discount_pct"] == 30
    assert exact["threshold_pct"] == 30
    assert exact["meets_threshold"] is True
    assert "operat" in exact["disclaimer"]

    just_under = compare_asking_price(
        70010,
        area_m2=1000,
        median_per_m2=100,
        valuation_ready=True,
    )
    assert just_under["asking_per_m2"] == 70.01
    assert just_under["discount_pct"] == 29.99
    assert just_under["meets_threshold"] is False

    deeper = compare_asking_price(50000, area_m2=1000, median_per_m2=100, valuation_ready=True)
    assert deeper["discount_pct"] == 50
    assert deeper["meets_threshold"] is True

    above = compare_asking_price(120000, area_m2=1000, median_per_m2=100, valuation_ready=True)
    assert above["discount_pct"] == -20
    assert above["meets_threshold"] is False

    no_area = compare_asking_price(50000, area_m2=None, median_per_m2=100, valuation_ready=True)
    assert no_area["comparable"] is False
    assert no_area["discount_pct"] is None


def test_two_deals_do_not_invent_a_range():
    parcel = box(0, 0, 10, 10)
    grouped = group_transactions(
        [
            _deal("a", "2026-01-01", 10000, 1000, "nieruchomoscGruntowaNiezabudowana", "1/1", 10, parcel),
            _deal("b", "2026-02-01", 30000, 1000, "nieruchomoscGruntowaNiezabudowana", "1/1", 20, parcel),
        ],
        parcel,
        3000,
    )
    report = build_valuation(grouped, area_m2=1000, area_source="test", today=date(2026, 12, 16))
    assert report["ready"] is False
    assert report["value_low"] is None
    assert report["n"] == 2


def test_kieg_table_html_reads_hectares_and_contour():
    html = """
    <table>
      <tr><td>Pole pow. w ewidencji gruntów (ha)</td><td>1.2300</td></tr>
      <tr><td>Grupa rejestrowa</td><td>7</td></tr>
      <tr><td>Oznaczenie użytku</td><td></td></tr>
      <tr><td>Oznaczenie konturu</td><td>RV,RIVb,Br/RV,RVI,W/RIVb,W/RV,W/RIVa,RIVa</td></tr>
      <tr><td>Data publikacji danych</td><td>2026-12-16</td></tr>
    </table>
    """
    parsed = parse_kieg_html(html)
    assert parsed["ok"] is True
    assert parsed["area_m2"] == 12300
    assert parsed["registry_group"] == "7"
    assert parsed["has_protected_soil_1_3"] is False
    assert "IVA" in parsed["classes"]


def test_osm_xml_keeps_roads_buildings_and_power_only():
    raw = b"""<?xml version="1.0" encoding="UTF-8"?>
    <osm>
      <node id="1" lat="51.90" lon="20.91"/>
      <node id="2" lat="51.901" lon="20.912"/>
      <node id="3" lat="51.902" lon="20.913"/>
      <way id="10">
        <nd ref="1"/><nd ref="2"/>
        <tag k="highway" v="residential"/>
        <tag k="name" v="Polna"/>
      </way>
      <way id="11">
        <nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="1"/>
        <tag k="building" v="yes"/>
      </way>
      <way id="12">
        <nd ref="2"/><nd ref="3"/>
        <tag k="power" v="line"/>
      </way>
      <way id="13">
        <nd ref="1"/><nd ref="3"/>
        <tag k="natural" v="wood"/>
      </way>
    </osm>
    """
    payload = osm_xml_to_payload(raw)
    kinds = {tuple(sorted((el["tags"] or {}).keys())) for el in payload["elements"]}
    assert len(payload["elements"]) == 3
    assert ("highway", "name") in kinds
    assert ("building",) in kinds
    assert ("power",) in kinds


def test_trial_status_counts_days_and_then_ends():
    start = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    end = start + timedelta(days=7)
    fresh = trial_status(start, end, now=start)
    assert fresh["active"] is True
    assert fresh["days_remaining"] == 7
    assert "Okres próbny jest aktywny" in fresh["message"]
    assert days_left_phrase(7) in fresh["message"]
    assert trial_status(start, end, now=start + timedelta(hours=1))["days_remaining"] == 7
    assert trial_status(start, end, now=start + timedelta(days=1))["days_remaining"] == 6
    last = trial_status(start, end, now=end - timedelta(seconds=1))
    assert last["active"] is True
    assert last["days_remaining"] == 1
    assert "został 1 dzień" in last["message"]
    ended = trial_status(start, end, now=end)
    assert ended["active"] is False
    assert ended["days_remaining"] == 0
    assert "zakończył" in ended["message"]
    assert "nie są wysyłane" in ended["message"]
    assert days_left_phrase(2) == "zostały 2 dni"
    assert days_left_phrase(5) == "zostało 5 dni"
    assert meets_discount_threshold(30, 30) is True
    assert meets_discount_threshold(29.99, 30) is False
    assert meets_discount_threshold(None, 30) is False


def test_opportunity_message_and_start_code_do_not_need_a_token():
    text = opportunity_message(
        teryt="140605_5.0041.26",
        asking_price_pln=80000,
        discount_pct=35.5,
        asking_per_m2=80,
        median_per_m2=124.03,
    )
    assert "140605_5.0041.26" in text
    assert "80 000" in text
    assert "35,5%" in text
    assert "Rejestru Cen Nieruchomości" in text
    assert "nie operat szacunkowy" in text
    assert text.startswith("Okazja · Radar Gruntów")
    assert start_payload("/start AB12CD34") == "AB12CD34"
    assert start_payload("/start@RadarBot AB12CD34") == "AB12CD34"
    assert start_payload("/start") == ""
    assert start_payload("cześć") is None


def test_telegram_client_uses_a_mocked_api_and_hides_the_token():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        if request.url.path.endswith("/sendMessage"):
            body = json.loads(request.content.decode())
            seen["body"] = body
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 9}})
        return httpx.Response(500, text="awaria")

    client = TelegramClient("super-secret-token", transport=httpx.MockTransport(handler))
    try:
        client.get_me()
        raise AssertionError("getMe powinien się nie udać")
    except TelegramError as exc:
        assert "super-secret-token" not in str(exc)
    sent = client.send_message(
        5,
        opportunity_message(teryt="140605_5.0041.26", asking_price_pln=80000, discount_pct=30),
    )
    assert sent["message_id"] == 9
    assert seen["path"].endswith("/sendMessage")
    assert "super-secret-token" not in seen["body"]["text"]
    assert seen["body"]["chat_id"] == 5
    assert "140605_5.0041.26" in seen["body"]["text"]
    assert "80 000" in seen["body"]["text"]
    client.close()


def test_subdivision_counts_plots_and_refuses_to_guess():
    wide = estimate_subdivision(16000, 80, 200)
    assert wide["status"] == "ok"
    assert wide["plots"] == 12
    assert wide["layout"] == "droga_wewnetrzna"
    assert wide["road_width_m"] == 6.5
    assert wide["target_m2"] == 1100
    assert wide["road_share_pct"] > 0
    assert "6,5" in " ".join(wide["assumptions"])

    shallow = estimate_subdivision(6000, 30, 200)
    assert shallow["status"] == "ok"
    assert shallow["plots"] == 5
    assert shallow["layout"] == "jeden_rzad_bez_drogi"
    assert shallow["road_share_pct"] == 0
    assert "zewnętrznej" in shallow["note"]

    narrow = estimate_subdivision(7200, 18, 400)
    assert narrow["status"] == "za_waska"
    assert narrow["plots"] is None
    assert "nie jest szacowana" in narrow["note"]

    missing = estimate_subdivision(None, None, None)
    assert missing["status"] == "brak_danych"
    assert missing["plots"] is None

    jagged = estimate_subdivision(5000, 100, 200)
    assert jagged["status"] == "ksztalt_nieregularny"
    assert jagged["plots"] is None

    tiny = estimate_subdivision(800, 40, 20)
    assert tiny["status"] == "za_mala"
    assert tiny["plots"] is None


def test_flip_margin_needs_both_sides_and_states_the_rcn_basis():
    subdivision = estimate_subdivision(16000, 80, 200)
    blocked = flip_account(
        purchase_pln=80000,
        subdivision=subdivision,
        median_per_m2=11.5,
        valuation_ready=False,
    )
    assert blocked["ready"] is False
    assert blocked["margin_pln"] is None
    assert blocked["margin_pct"] is None
    assert "3" in blocked["reason"]

    no_price = flip_account(
        purchase_pln=None,
        subdivision=subdivision,
        median_per_m2=11.5,
        valuation_ready=True,
    )
    assert no_price["ready"] is False
    assert no_price["gross_value_pln"] == 12 * 1100 * 11.5 or no_price["gross_value_pln"] == round(12 * 1100 * 11.5)
    assert no_price["margin_pln"] is None
    assert "mediana RCN" in no_price["basis"]

    deal = flip_account(
        purchase_pln=80000,
        subdivision=subdivision,
        median_per_m2=11.5,
        valuation_ready=True,
    )
    assert deal["ready"] is True
    assert deal["gross_value_pln"] == round(12 * 1100 * 11.5)
    assert deal["margin_pln"] == deal["gross_value_pln"] - 80000
    assert deal["margin_pct"] == round((deal["margin_pln"] / 80000) * 100, 2)
    assert deal["costs_included"] is False
    assert deal["layout_note"] is None
    assert "nie są odjęte" in deal["costs_note"]
    assert "operat" in deal["disclaimer"]
    assert deal["disclaimer"].count("operat") == 1

    shallow_deal = flip_account(
        purchase_pln=80000,
        subdivision=estimate_subdivision(6000, 30, 200),
        median_per_m2=11.5,
        valuation_ready=True,
    )
    assert "drogi wewnętrznej" in shallow_deal["layout_note"]

    with_costs = flip_account(
        purchase_pln=80000,
        subdivision=subdivision,
        median_per_m2=11.5,
        valuation_ready=True,
        costs_pln=10000,
    )
    assert with_costs["margin_pln"] == deal["margin_pln"] - 10000
    assert with_costs["costs_included"] is True
    assert "Odjęto" in with_costs["costs_note"]

    no_split = flip_account(
        purchase_pln=80000,
        subdivision=narrow_split(),
        median_per_m2=11.5,
        valuation_ready=True,
    )
    assert no_split["ready"] is False
    assert no_split["margin_pln"] is None


def narrow_split():
    return estimate_subdivision(7200, 18, 400)


def test_verdict_uses_known_facts_and_does_not_guess_ouz():
    good = _card(status="ok", plots=8)
    unknown = parcel_verdict(good)
    assert unknown["code"] == "nadaje_sie"
    assert unknown["label"] == "Nadaje się do podziału"
    refreshed = refresh_verdict_wording(
        {"code": "odpusc", "label": "nie nadaje się pod podział", "reason": "Nie nadaje się pod podział: jest chroniona gleba klas I–III."}
    )
    assert refreshed["code"] == "odpusc"
    assert refreshed["label"] == "Nie nadaje się do podziału"
    assert refreshed["reason"].startswith("Nie nadaje się do podziału:")
    assert "nie sprawdzono" in unknown["reason"]
    assert "poza obszarem" not in unknown["reason"]
    assert "warunkach zabudowy" in unknown["reason"]
    assert "na pewno dostanie" not in unknown["reason"]

    priced = parcel_verdict(good, price_below_median=True)
    assert priced["code"] == "nadaje_sie"
    assert "wyraźnie poniżej" in priced["reason"]

    expensive = parcel_verdict(good, price_below_median=False)
    assert expensive["code"] == "sprawdz"
    assert "nie jest wyraźnie poniżej" in expensive["reason"]

    partial = parcel_verdict({**good, "natura": {"value": None}}, price_below_median=True)
    assert partial["code"] == "sprawdz"
    assert "Natury 2000 nie sprawdzono" in partial["reason"]
    assert "wyraźnie poniżej" in partial["reason"]

    outside = parcel_verdict({**good, "plan_ogolny": {"in_ouz": False, "status": "poza_ouz"}})
    assert outside["code"] == "sprawdz"
    assert "poza obszarem uzupełnienia zabudowy" in outside["reason"]
    assert "na pewno" not in outside["reason"]

    inside = parcel_verdict({**good, "plan_ogolny": {"in_ouz": True, "status": "w_ouz"}})
    assert inside["code"] == "nadaje_sie"
    assert "obszarze uzupełnienia zabudowy" in inside["reason"]
    assert "To nie oznacza" in inside["reason"]

    for key, value, needle in (
        ("flood", True, "zalew"),
        ("natura", True, "Natura 2000"),
    ):
        blocked = parcel_verdict({**good, key: {"value": value}})
        assert blocked["code"] == "odpusc"
        assert blocked["label"] == "Nie nadaje się do podziału"
        assert blocked["reason"].startswith("Nie nadaje się do podziału:")
        assert needle in blocked["reason"]
    soil = parcel_verdict({**good, "soil": {"has_protected_soil_1_3": True}})
    assert soil["code"] == "odpusc"
    assert "I–III" in soil["reason"]
    no_road = parcel_verdict({**good, "road": {"direct_public_road_access": False}})
    assert no_road["code"] == "odpusc"
    assert "drog" in no_road["reason"]

    narrow = parcel_verdict({**good, "subdivision": estimate_subdivision(7200, 18, 400)})
    assert narrow["code"] == "odpusc"
    assert "podział" in narrow["reason"]

    unchecked = parcel_verdict({**good, "flood": {"value": None}, "subdivision": {"status": "brak_danych", "plots": None}})
    assert unchecked["code"] == "sprawdz"
    assert "nie sprawdzono" in unchecked["reason"]


def test_flip_alert_gate_and_empty_area():
    good = _card(status="ok", plots=4)
    assert flip_gate_reason(good) is None
    assert flip_gate_reason({**good, "subdivision": {"status": "brak_danych", "plots": None}}) is None
    assert flip_gate_reason({**good, "subdivision": estimate_subdivision(7200, 18, 400)})
    assert flip_gate_reason({**good, "flood": {"value": True}})
    assert flip_gate_reason({**good, "flood": {"value": None}})
    assert flip_gate_reason({**good, "road": {"direct_public_road_access": False}})
    assert flip_gate_reason({**good, "soil": {"has_protected_soil_1_3": None}})
    assert flip_gate_reason({**good, "natura": {"value": True}})

    parcel = {"county": "powiat grójecki", "commune": "Grójec", "precinct": "Zakrzewska Wola", "voivodeship": "mazowieckie"}
    assert subscriber_area_matches(None, parcel) is True
    assert subscriber_area_matches("  ", parcel) is True
    assert subscriber_area_matches("powiat grójecki", parcel) is True
    assert subscriber_area_matches("Grójec", parcel) is True
    assert subscriber_area_matches("powiat piaseczyński", parcel) is False
    assert subscriber_area_matches("Warszawa", parcel) is False


def test_tender_parser_keeps_only_fields_present_in_the_notice():
    text = """
1 2026-12-17 11:00 SZ Krasne lub ZOOM* mławski Lipowiec Kościelny Rumoka 550 sprzedaż ustny nieograniczony niezabudowana 0,43 16 200,00 zł SZ Krasne US/152/PFZ/2026
6 2027-01-15 10:00 OT w Warszawie piaseczyński Piaseczno Karolin PGR 8/6 dzierżawa ustny ograniczony niezabudowana 4,9493 28,00 dt EK UD/033/004/2026
5 2027-01-14 11:00 OT w Warszawie cieszyński Strumień Drogomyśl
762/1 sprzedaż ustny nieograniczony nierolna zabudowana 3,3960 2 597 000,00 zł RCZ US/155/256/2026
"""
    items = parse_kowr_schedule(text, source_url="https://www.gov.pl/attachment/test", source_name="KOWR OT Warszawa — harmonogram")
    assert len(items) == 2
    first = items[0]
    assert first["price_total"] == 16200
    dotted = parse_kowr_schedule(
        "3 21.01.2027 11:00 SZ Krasne ciechanowski Regimin Karniewo 126 sprzedaż ustny nieograniczony nierolna, niezabudowana 0,9307 165 750,00 zł SZ Krasne US/157/PFZ/2026",
        source_url="https://www.gov.pl/attachment/test",
        source_name="KOWR",
    )
    assert dotted[0]["price_total"] == 165750
    assert dotted[0]["deadline"] == "2027-01-21 11:00"
    assert first["deadline"] == "2026-12-17 11:00"
    assert first["area_m2"] == 4300
    assert first["teryt"] is None
    assert "mławski" in first["title"]
    assert first["url"].startswith("https://www.gov.pl/")
    assert items[1]["price_total"] == 2597000
    assert "dzierżawa" not in " ".join(item["title"].lower() for item in items)

    page = """
    <a href="/attachment/abc">Harmonogram na miesiąc</a>
    <a href="/web/kowr/harmonogramy">Harmonogramy</a>
    """
    assert harmonogram_pdf_url(page, "https://www.gov.pl/web/kowr/ot-warszawa2") == "https://www.gov.pl/attachment/abc"

    html = """
    <a href="/ogloszenie/1">Ogłoszenie o sprzedaży działki gruntu w Grójcu, cena 80 000,00 zł, termin 20.12.2026, 140605_5.0041.26</a>
    <a href="/lokal">Przetarg na wynajem lokalu użytkowego</a>
    <a href="https://www.otodom.pl/oferta">Sprzedaż działki</a>
    """
    parsed = parse_bip_land_sales(html, page_url="https://bip.grojecmiasto.pl/lista", source_name="BIP Grójec")
    assert len(parsed) == 1
    assert parsed[0]["price_total"] == 80000
    assert parsed[0]["teryt"] == "140605_5.0041.26"
    assert parsed[0]["deadline"] == "2026-12-20"
    assert parsed[0]["url"] == "https://bip.grojecmiasto.pl/ogloszenie/1"


def _card(status="ok", plots=4):
    return {
        "road": {"direct_public_road_access": True},
        "soil": {"has_protected_soil_1_3": False},
        "flood": {"value": False},
        "natura": {"value": False},
        "plan_ogolny": {"in_ouz": None, "status": "brak_danych"},
        "subdivision": {"status": status, "plots": plots},
    }


def _deal(tid, day, price, area, kind, share, distance_m, parcel):
    minx, miny, maxx, maxy = parcel.bounds
    x = maxx + distance_m
    return {
        "transaction_id": tid,
        "price": price,
        "document_date": date.fromisoformat(day),
        "kind": kind,
        "market": "wolnyRynek",
        "share": share,
        "use": "gruntyRolne",
        "mpzp": "",
        "parcel_id": tid,
        "area_raw": area,
        "area_m2": area,
        "nier_area_raw": area,
        "geom": box(x, miny, x + 5, miny + 5),
        "buyer": "osobaFizyczna",
        "seller": "osobaFizyczna",
    }
