"""Okolica z OSM: geometria, nazwy, węzły i brak danych nie wywraca wyniku."""

from shapely.geometry import box
from shapely.ops import transform
from pyproj import Transformer

from app.surroundings import format_distance_m, summarize_surroundings

TO_2180 = Transformer.from_crs(4326, 2180, always_xy=True)


def _parcel():
    geom = box(20.9128, 51.8983, 20.9140, 51.9012)
    return transform(TO_2180.transform, geom)


def test_surroundings_uses_geometry_names_and_junction():
    parcel = _parcel()
    payload = {
        "elements": [
            {
                "type": "way",
                "tags": {"highway": "trunk", "ref": "S7"},
                "geometry": [
                    {"lat": 51.905, "lon": 20.930},
                    {"lat": 51.910, "lon": 20.940},
                ],
            },
            {
                "type": "node",
                "tags": {"highway": "motorway_junction", "name": "Grójec"},
                "lat": 51.908,
                "lon": 20.935,
            },
            {
                "type": "way",
                "tags": {"highway": "primary", "ref": "50"},
                "geometry": [
                    {"lat": 51.901, "lon": 20.940},
                    {"lat": 51.902, "lon": 20.950},
                ],
            },
            {
                "type": "way",
                "tags": {"highway": "secondary", "ref": "722", "name": "Grójecka"},
                "geometry": [
                    {"lat": 51.9012, "lon": 20.920},
                    {"lat": 51.9012, "lon": 20.925},
                ],
            },
            {"type": "node", "tags": {"highway": "bus_stop", "name": "Lesznowola II 01"}, "lat": 51.901, "lon": 20.918},
            {"type": "node", "tags": {"shop": "convenience", "name": "Dino"}, "lat": 51.905, "lon": 20.920},
            {"type": "node", "tags": {"amenity": "school", "name": "PSP Lesznowola"}, "lat": 51.906, "lon": 20.922},
            {"type": "node", "tags": {"place": "town", "name": "Grójec"}, "lat": 51.86, "lon": 20.87},
            {"type": "node", "tags": {"place": "village", "name": "Zakrzewska Wola"}, "lat": 51.900, "lon": 20.913},
            {"type": "node", "tags": {"historic": "manor", "name": "Pałacyk Lesznowola"}, "lat": 51.9005, "lon": 20.920},
            {
                "type": "way",
                "tags": {"landuse": "forest"},
                "geometry": [
                    {"lat": 51.8983, "lon": 20.9128},
                    {"lat": 51.8983, "lon": 20.9140},
                    {"lat": 51.8975, "lon": 20.9140},
                    {"lat": 51.8975, "lon": 20.9128},
                    {"lat": 51.8983, "lon": 20.9128},
                ],
            },
            {
                "type": "way",
                "tags": {"building": "yes"},
                "geometry": [
                    {"lat": 51.9014, "lon": 20.9142},
                    {"lat": 51.9014, "lon": 20.9145},
                    {"lat": 51.9016, "lon": 20.9145},
                    {"lat": 51.9016, "lon": 20.9142},
                    {"lat": 51.9014, "lon": 20.9142},
                ],
            },
            {
                "type": "way",
                "tags": {"natural": "water"},
                "geometry": [
                    {"lat": 51.896, "lon": 20.910},
                    {"lat": 51.896, "lon": 20.911},
                    {"lat": 51.895, "lon": 20.911},
                    {"lat": 51.895, "lon": 20.910},
                    {"lat": 51.896, "lon": 20.910},
                ],
            },
            {"type": "node", "tags": {"railway": "halt", "name": "Grójec"}, "lat": 51.86, "lon": 20.86},
            {
                "type": "way",
                "tags": {"railway": "rail"},
                "geometry": [
                    {"lat": 51.859, "lon": 20.859},
                    {"lat": 51.861, "lon": 20.861},
                ],
            },
            {"type": "node", "tags": {"railway": "station", "name": "Szczaki Złotokłos"}, "lat": 51.90, "lon": 20.95},
            {
                "type": "way",
                "tags": {"railway": "narrow_gauge"},
                "geometry": [
                    {"lat": 51.899, "lon": 20.949},
                    {"lat": 51.901, "lon": 20.951},
                ],
            },
        ]
    }
    summary = summarize_surroundings(payload, parcel)
    assert summary["available"] is True
    kinds = {item["kind"]: item for item in summary["items"]}
    assert kinds["expressway"]["name"] == "S7, węzeł Grójec"
    assert "wjazd na" not in kinds["expressway"]["name"]
    assert kinds["national_road"]["name"] == "DK50"
    assert kinds["regional_road"]["name"] == "DW 722 (Grójecka)"
    assert kinds["forest"]["adjacent"] is True
    assert kinds["forest"]["name"] == "kompleks leśny"
    assert kinds["forest"]["drive_min"] is None
    assert kinds["water"]["name"] == "zbiornik wodny"
    assert kinds["water"]["drive_min"] is None
    assert kinds["bus_stop"]["drive_min"] is None
    assert kinds["bus_stop"]["walk_min"] >= 1
    assert kinds["shop"]["drive_min"] is None or kinds["shop"]["distance_m"] >= 400
    assert "najbliższe zabudowania" in kinds["settlement"]["name"]
    assert "Zakrzewska Wola" in kinds["settlement"]["name"]
    assert kinds["rail"]["name"] == "Grójec"
    assert kinds["town"]["drive_min"]
    assert summary["heritage"][0]["name"] == "Pałacyk Lesznowola"
    assert "linii prostej" in summary["note"]
    assert "Okolica" in summary["character"]
    assert "sklep" in summary["character"]
    assert "szkoła" in summary["character"]
    assert "przystanek" in summary["character"]


def test_unnamed_and_narrow_gauge_and_distance_format():
    parcel = _parcel()
    payload = {
        "elements": [
            {
                "type": "way",
                "tags": {"railway": "narrow_gauge"},
                "geometry": [
                    {"lat": 51.900, "lon": 20.916},
                    {"lat": 51.901, "lon": 20.917},
                ],
            },
            {"type": "node", "tags": {"railway": "station", "name": "Piaseczyńska"}, "lat": 51.9002, "lon": 20.9162},
        ]
    }
    summary = summarize_surroundings(payload, parcel)
    kinds = {item["kind"]: item for item in summary["items"]}
    assert "rail" not in kinds
    assert format_distance_m(2500) == "2,5 km"
    assert format_distance_m(890) == "890 m"
    assert format_distance_m(0) == "0 m"
    assert format_distance_m(12, adjacent=True) == "przylega do działki"


def test_overpass_rejects_remark_and_nodes_only_when_ways_expected():
    from app.surroundings import _payload_problem

    assert _payload_problem({"remark": "runtime error: Query timed out", "elements": [{"type": "node"}]}, True)
    assert _payload_problem({"elements": [{"type": "node", "id": 1}]}, True) == "brak linii i obszarów"
    assert _payload_problem({"elements": [{"type": "way", "id": 2}]}, True) is None
    assert _payload_problem({"elements": [{"type": "node", "id": 1}]}, False) is None


def test_surroundings_failure_payload_is_not_required():
    parcel = box(0, 0, 10, 10)
    summary = summarize_surroundings({"elements": []}, parcel)
    assert summary["available"] is True
    assert summary["items"] == []


def test_overpass_endpoints_include_fallbacks():
    from app.config import OVERPASS_ENDPOINTS

    joined = " ".join(OVERPASS_ENDPOINTS)
    assert "overpass-api.de" in joined
    assert "overpass.kumi.systems" in joined
    assert "overpass.private.coffee" in joined
    assert "maps.mail.ru" in joined
