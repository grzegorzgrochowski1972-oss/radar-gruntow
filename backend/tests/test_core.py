"""Testy logiki, która nie może zgadywać danych."""

import json
from datetime import date, datetime, timedelta, timezone

import httpx
from shapely.geometry import LineString, Polygon, box

from app.geometry import assess_vectors, shape_metrics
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
