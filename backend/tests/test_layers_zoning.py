"""Testy warstw mapy, EZiUDP, przecięcia stref i flipa przy mieszanym planie."""

from datetime import date
from pathlib import Path

from shapely.geometry import box

from app.eziudp import parse_eziudp_html, parse_eziudp_json
from app.flip import estimate_subdivision_for_zoning, flip_account
from app.valuation import built_up_or_urban, customer_headline, zone_valuation, zone_weighted_estimate
from app.wms_proxy import (
    make_white_transparent,
    reproject_bbox,
    tile_bounds_3857,
    warp_2180_image_to_3857_tile,
    TO_2180,
)
from app.zoning import (
    geom_2180_to_wgs84_geojson,
    parse_wfs_gml,
    serializable_zoning,
    split_parcel_by_zones,
    unavailable_zoning,
    zone_geojson_wgs84,
)
from PIL import Image

FIXTURES = Path(__file__).parent / "fixtures"


def test_eziudp_html_parser_reads_grojec_municipal_services():
    html = (FIXTURES / "eziudp_140605.html").read_text(encoding="utf-8")
    parsed = parse_eziudp_html(html, gmina_teryt="140605")
    assert parsed["emuia"]["wms"] == "https://www.punktyadresowe.pl/cgi-bin/emuia/140605"
    assert parsed["mpzp"]["wfs"] == "https://vmpzp.igeomap.pl/cgi-bin/plany/140605"
    assert parsed["pog"]["wms"] == "https://pog.igeomap.pl/cgi-bin/pog/140605"
    assert parsed["pog"]["available"] is True
    assert "studium" in (parsed["sui_kzp"]["wms"] or "")


def test_eziudp_json_parser_prefers_wfs_over_atom():
    payload = """
    {"data":[
      {"zbior":"Zbiór danych przestrzennych dla planu ogólnego gminy (POG)",
       "uslugi":{"przegladania":["WMS=https://pog.igeomap.pl/cgi-bin/pog/140605"],
                 "pobierania":["WFS=https://pog.igeomap.pl/cgi-bin/pog/140605","ATOM=https://mpzp.igeomap.pl/atom/pog/140605/"]}}
    ]}
    """
    parsed = parse_eziudp_json(payload, gmina_teryt="140605")
    assert parsed["pog"]["wfs"] == "https://pog.igeomap.pl/cgi-bin/pog/140605"
    assert parsed["mpzp"]["available"] is False


def test_wms_tile_bbox_reprojects_from_3857_to_2180():
    bounds = tile_bounds_3857(17, 73150, 43354)
    assert bounds[0] < bounds[2] and bounds[1] < bounds[3]
    # Kafelek nad Zakrzewską Wolą.
    assert 2_327_000 < bounds[0] < 2_329_000
    assert 6_781_000 < bounds[1] < 6_783_000
    converted = reproject_bbox(bounds, TO_2180, pad_ratio=0)
    assert 631_400 < converted[0] < 631_700
    assert 449_700 < converted[1] < 449_900
    assert converted[2] > converted[0]
    assert converted[3] > converted[1]


def test_white_background_becomes_transparent_and_warp_keeps_color():
    image = Image.new("RGBA", (8, 8), (255, 255, 255, 255))
    image.putpixel((3, 3), (254, 239, 100, 255))
    punched = make_white_transparent(image)
    assert punched.getpixel((0, 0))[3] == 0
    assert punched.getpixel((3, 3))[3] == 255
    tile = tile_bounds_3857(17, 73150, 43354)
    source_bounds = reproject_bbox(tile, TO_2180, pad_ratio=0.04)
    warped = warp_2180_image_to_3857_tile(punched, source_bounds, tile, size=16)
    assert warped.size == (16, 16)
    alphas = [warped.getpixel((x, y))[3] for x in range(16) for y in range(16)]
    assert min(alphas) == 0
    assert max(alphas) > 0


def test_zoning_split_percentages_for_synthetic_and_gml_parcel():
    parcel = box(0, 0, 40, 300)
    pog = [
        {
            "geom": box(0, 165, 40, 300),
            "code": "163SJ",
            "symbol": "SJ",
            "description": "strefa wielofunkcyjna z zabudową mieszkaniową jednorodzinną",
            "class": "building",
        },
        {
            "geom": box(0, 0, 40, 155),
            "code": "60SR",
            "symbol": "SR",
            "description": "strefa produkcji rolniczej",
            "class": "agricultural",
        },
        {
            "geom": box(0, 155, 40, 165),
            "code": "61SI",
            "symbol": "SI",
            "description": "strefa infrastrukturalna",
            "class": "road",
        },
    ]
    ouz = [
        {
            "geom": box(0, 200, 40, 250),
            "code": "278OUZ",
            "symbol": "OUZ",
            "description": "obszar uzupełnienia zabudowy",
            "class": None,
        }
    ]
    result = split_parcel_by_zones(parcel, pog, [], ouz)
    assert result["available"] is True
    assert result["split"] is True
    assert result["building_m2"] == 5400
    assert result["agricultural_m2"] == 6200
    assert result["road_m2"] == 400
    total = result["building_m2"] + result["agricultural_m2"] + result["road_m2"] + result["other_m2"]
    assert abs(total - parcel.area) < 2
    assert result["ouz_m2"] == 2000
    assert result["ouz_pct"] == 16.7
    codes = {item["code"] for item in result["pog_zones"]}
    assert {"163SJ", "60SR", "61SI"} <= codes
    geojson = result["zone_geojson"]
    assert geojson["type"] == "FeatureCollection"
    classes = {feature["properties"]["class"] for feature in geojson["features"]}
    assert classes == {"building", "non_building", "road", "ouz"}
    serial = serializable_zoning(result)
    assert "features" not in serial
    assert serial["zone_geojson"]["features"]


def test_gml_parser_reads_wfs_coordinates_and_labels():
    xml = """
    <wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs" xmlns:gml="http://www.opengis.net/gml" xmlns:ms="http://mapserver.gis.umn.edu/mapserver">
      <gml:featureMember>
        <ms:app.StrefaPlanistyczna>
          <ms:msGeometry>
            <gml:Polygon srsName="EPSG:2180">
              <gml:outerBoundaryIs>
                <gml:LinearRing>
                  <gml:coordinates>0,0 10,0 10,10 0,10 0,0</gml:coordinates>
                </gml:LinearRing>
              </gml:outerBoundaryIs>
            </gml:Polygon>
          </ms:msGeometry>
          <ms:oznaczenie>163SJ</ms:oznaczenie>
          <ms:symbol>SJ</ms:symbol>
          <ms:nazwa_title>strefa wielofunkcyjna z zabudową mieszkaniową jednorodzinną</ms:nazwa_title>
        </ms:app.StrefaPlanistyczna>
      </gml:featureMember>
    </wfs:FeatureCollection>
    """
    features = parse_wfs_gml(xml, kind="pog")
    assert len(features) == 1
    assert features[0]["code"] == "163SJ"
    assert features[0]["class"] == "building"
    assert abs(features[0]["geom"].area - 100) < 0.01


def test_mixed_zone_subdivision_uses_building_part_only():
    zoning = {
        "available": True,
        "split": True,
        "building_m2": 5223.1,
        "agricultural_m2": 6723.8,
        "road_m2": 175.5,
        "building_shape": {"min_width_m": 37.6, "max_length_m": 140.3},
    }
    mixed = estimate_subdivision_for_zoning(12122.5, 38.0, 323.6, zoning)
    whole = estimate_subdivision_for_zoning(12122.5, 38.0, 323.6, {"available": False})
    assert whole["plots"] == 11
    assert mixed["scope"] == "strefa_budowlana"
    assert mixed["plots"] == 4
    assert mixed["agricultural_area_m2"] == 6723.8
    assert mixed["zoning_road_m2"] == 175.5
    assert "strefy budowlanej" in mixed["note"]


def test_mixed_flip_needs_both_rates_and_never_invents_them():
    zoning = {
        "available": True,
        "split": True,
        "building_m2": 5223.1,
        "agricultural_m2": 6723.8,
        "road_m2": 175.5,
    }
    subdivision = estimate_subdivision_for_zoning(
        12122.5,
        38.0,
        323.6,
        {**zoning, "building_shape": {"min_width_m": 37.6, "max_length_m": 140.3}},
    )
    blocked = flip_account(
        purchase_pln=80000,
        subdivision=subdivision,
        median_per_m2=20,
        valuation_ready=True,
        zoning=zoning,
        building_rcn={"ready": False, "n": 2, "median_per_m2": 40},
        agricultural_rcn={"ready": False, "n": 1, "median_per_m2": 8},
    )
    assert blocked["mixed"] is True
    assert blocked["ready"] is False
    assert blocked["margin_pln"] is None
    assert blocked["building_rate_per_m2"] is None
    assert "nie są wymyślane" in (blocked["reason"] or "").lower()

    user_rates = flip_account(
        purchase_pln=80000,
        subdivision=subdivision,
        median_per_m2=None,
        valuation_ready=False,
        zoning=zoning,
        building_rate_per_m2=50,
        agricultural_rate_per_m2=10,
        costs_pln=5000,
    )
    assert user_rates["ready"] is True
    assert user_rates["building_rate_source"] == "user"
    assert user_rates["agricultural_rate_source"] == "user"
    building_value = round(4 * 1100 * 50)
    farm_value = round(6723.8 * 10)
    assert user_rates["building_value_pln"] == building_value
    assert user_rates["agricultural_value_pln"] == farm_value
    assert user_rates["gross_value_pln"] == building_value + farm_value
    assert user_rates["margin_pln"] == user_rates["gross_value_pln"] - 5000 - 80000
    assert "wpisana ręcznie" in user_rates["basis"]

    rcn_ready = flip_account(
        purchase_pln=90000,
        subdivision=subdivision,
        median_per_m2=None,
        valuation_ready=False,
        zoning=zoning,
        building_rcn={"ready": True, "n": 4, "median_per_m2": 40},
        agricultural_rcn={"ready": True, "n": 3, "median_per_m2": 8},
    )
    assert rcn_ready["building_rate_source"] == "rcn"
    assert rcn_ready["agricultural_rate_source"] == "rcn"
    assert rcn_ready["ready"] is True


def test_zone_valuation_needs_five_comparable_sales():
    deals = [
        {
            "date": "2026-01-01",
            "market": "wolnyRynek",
            "kind": "nieruchomoscGruntowaNiezabudowana",
            "share": "1/1",
            "price_per_m2": 10,
            "area_m2": 1000,
        },
        {
            "date": "2026-02-01",
            "market": "wolnyRynek",
            "kind": "nieruchomoscGruntowaNiezabudowana",
            "share": "1/1",
            "price_per_m2": 12,
            "area_m2": 1100,
        },
    ]
    thin = zone_valuation(deals, area_m2=5000, today=date(2026, 12, 16))
    assert thin["ready"] is False
    assert thin["median_per_m2"] is None
    for index, rate in enumerate((14, 16, 18), start=3):
        deals.append(
            {
                "date": f"2026-0{index}-01",
                "market": "wolnyRynek",
                "kind": "nieruchomoscGruntowaNiezabudowana",
                "share": "1/1",
                "price_per_m2": rate,
                "area_m2": 900,
                "use": "gruntyRolne",
                "distance_m": 100 * index,
            }
        )
    ready = zone_valuation(deals, area_m2=1200, parcel_area_m2=1200, today=date(2026, 12, 16))
    assert ready["ready"] is True
    assert ready["median_per_m2"] == 14
    assert ready["n"] == 5
    assert ready["fallback"] == "strefa 0,3–3×"


def test_zone_valuation_skips_built_up_and_falls_back_when_area_is_thin():
    deals = []
    for index in range(6):
        deals.append(
            {
                "date": "2026-01-01",
                "market": "wolnyRynek",
                "kind": "nieruchomoscGruntowaNiezabudowana",
                "share": "1/1",
                "price_per_m2": 20 + index,
                "area_m2": 800,
                "use": "gruntyRolne",
                "distance_m": 200 + index,
            }
        )
    deals.append(
        {
            "date": "2026-02-01",
            "market": "wolnyRynek",
            "kind": "nieruchomoscGruntowaZabudowana",
            "share": "1/1",
            "price_per_m2": 400,
            "area_m2": 5000,
            "use": "gruntyZabudowaneIZurbanizowane",
            "distance_m": 50,
        }
    )
    assert built_up_or_urban(deals[-1]) is True
    # 800 m² is outside 0,3–3× of 5 000 m² and outside 0,2–5×, so the zone filter falls back.
    summary = zone_valuation(deals, area_m2=5000, parcel_area_m2=12000, today=date(2026, 12, 16))
    assert summary["ready"] is True
    assert summary["n"] == 6
    assert summary["fallback"] == "bez filtra powierzchni"
    assert summary["median_per_m2"] == 22.5
    estimate = zone_weighted_estimate(
        {"building_m2": 5000, "agricultural_m2": 5000},
        {
            "building": summary,
            "agricultural": summary,
        },
    )
    assert estimate["value_low"] <= estimate["value_median"] <= estimate["value_high"]
    headline = customer_headline(
        {"ready": True, "value_median": 268140, "value_low": 70971, "value_high": 432960},
        {"value_median": 482979, "value_low": 190266, "value_high": 870401, "value_p40": 300000, "value_p60": 400000},
    )
    assert headline["mode"] == "two_methods"
    assert headline["low_tys"] == 268
    assert headline["high_tys"] == 483
    assert "jak gruntu rolnego" not in headline["note"]
    assert "typowej (środkowej) stawce z okolicy" in headline["note"]
    assert "części budowlanej i rolnej" in headline["note"]
    assert "percentyl" not in headline["note"]
    sparse = customer_headline(
        {
            "ready": True,
            "value_median": 268140,
            "value_low": 70971,
            "value_high": 432960,
            "value_p40": 180000,
            "value_p60": 310000,
        },
        None,
    )
    assert sparse["sparse"] is True
    assert sparse["value_low"] == 180000
    assert sparse["value_high"] == 310000


def test_single_zone_flip_behavior_stays_when_no_split():
    from app.flip import estimate_subdivision

    subdivision = estimate_subdivision(16000, 80, 200)
    deal = flip_account(
        purchase_pln=80000,
        subdivision=subdivision,
        median_per_m2=11.5,
        valuation_ready=True,
        zoning={"available": True, "split": False},
    )
    assert deal["mixed"] is False
    assert deal["gross_value_pln"] == round(12 * 1100 * 11.5)


def _walk_coords(node, acc):
    if not node:
        return
    if isinstance(node[0], (int, float)):
        acc.append(node)
        return
    for child in node:
        _walk_coords(child, acc)


def _sample_split_2180():
    # Okolice Zakrzewskiej Woli w EPSG:2180, nie w stopniach.
    parcel = box(631520, 449760, 631560, 450060)
    pog = [
        {
            "geom": box(631520, 449925, 631560, 450060),
            "code": "163SJ",
            "symbol": "SJ",
            "description": "strefa wielofunkcyjna z zabudową mieszkaniową jednorodzinną",
            "class": "building",
        },
        {
            "geom": box(631520, 449760, 631560, 449915),
            "code": "60SR",
            "symbol": "SR",
            "description": "strefa produkcji rolniczej",
            "class": "agricultural",
        },
        {
            "geom": box(631520, 449915, 631560, 449925),
            "code": "61SI",
            "symbol": "SI",
            "description": "strefa infrastrukturalna",
            "class": "road",
        },
    ]
    ouz = [
        {
            "geom": box(631520, 449960, 631560, 450020),
            "code": "278OUZ",
            "symbol": "OUZ",
            "description": "obszar uzupełnienia zabudowy",
            "class": None,
        }
    ]
    return split_parcel_by_zones(parcel, pog, [], ouz)


def test_zone_geojson_is_wgs84_for_four_categories():
    result = _sample_split_2180()
    geojson = result["zone_geojson"]
    assert geojson["type"] == "FeatureCollection"
    by_class = {feature["properties"]["class"]: feature for feature in geojson["features"]}
    assert set(by_class) == {"building", "non_building", "road", "ouz"}
    for feature in geojson["features"]:
        assert feature["type"] == "Feature"
        geometry = feature["geometry"]
        assert geometry["type"] in {"Polygon", "MultiPolygon"}
        coords = []
        _walk_coords(geometry["coordinates"], coords)
        assert coords
        for lon, lat in coords:
            assert 14 <= lon <= 25
            assert 48 <= lat <= 56
            assert round(lon, 6) == lon
            assert round(lat, 6) == lat
            assert abs(lon) < 180 and abs(lat) < 90


def test_unavailable_zoning_returns_empty_zone_geojson():
    empty = unavailable_zoning("WFS nie odpowiedział.")
    assert empty["available"] is False
    assert empty["zone_geojson"] == {"type": "FeatureCollection", "features": []}
    serial = serializable_zoning(empty)
    assert serial["zone_geojson"]["features"] == []
    assert geom_2180_to_wgs84_geojson(None) is None
    assert zone_geojson_wgs84({})["features"] == []
