"""Okolica z OSM: odległość w linii prostej i brak danych nie wywraca wyniku."""

from shapely.geometry import box

from app.surroundings import summarize_surroundings


def test_surroundings_picks_nearest_named_places_and_heritage():
    parcel = box(631560, 449880, 631640, 450040)
    payload = {
        "elements": [
            {"type": "way", "tags": {"highway": "trunk", "ref": "S7", "name": "S7"}, "center": {"lat": 51.9, "lon": 20.91}},
            {"type": "node", "tags": {"highway": "bus_stop", "name": "Zakrzew"}, "lat": 51.901, "lon": 20.914},
            {"type": "node", "tags": {"shop": "convenience", "name": "Sklep"}, "lat": 51.902, "lon": 20.915},
            {"type": "node", "tags": {"amenity": "school", "name": "Szkoła"}, "lat": 51.903, "lon": 20.916},
            {"type": "node", "tags": {"place": "town", "name": "Grójec"}, "lat": 51.86, "lon": 20.87},
            {"type": "node", "tags": {"historic": "chapel", "name": "Kapliczka"}, "lat": 51.9005, "lon": 20.9138},
            {"type": "way", "tags": {"landuse": "forest"}, "center": {"lat": 51.899, "lon": 20.912}},
        ]
    }
    summary = summarize_surroundings(payload, parcel)
    assert summary["available"] is True
    kinds = {item["kind"]: item for item in summary["items"]}
    assert "expressway" in kinds
    assert kinds["expressway"]["name"] == "S7"
    assert kinds["bus_stop"]["distance_m"] >= 0
    assert summary["heritage"][0]["name"] == "Kapliczka"
    assert "linii prostej" in summary["note"]
    assert summary["character"]


def test_surroundings_failure_payload_is_not_required():
    parcel = box(0, 0, 10, 10)
    summary = summarize_surroundings({"elements": []}, parcel)
    assert summary["available"] is True
    assert summary["items"] == []
