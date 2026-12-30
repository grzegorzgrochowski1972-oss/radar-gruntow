"""Uzbrojenie z rysunku warstwy WMS: przecięcie, granica i brak sieci."""

from PIL import Image
from shapely.geometry import box

from app.flip import parcel_verdict
from app.gesut import classify_layer_image


def test_layer_image_detects_crossing_and_nearby_lines():
    parcel = box(0, 0, 20, 40)
    bounds = (-10, -10, 30, 50)
    image = Image.new("RGBA", (40, 60), (0, 0, 0, 0))
    # Pionowa linia przez środek działki.
    for y in range(10, 50):
        image.putpixel((20, y), (255, 0, 0, 255))
    crossing = classify_layer_image(image, parcel, bounds)
    assert crossing["status"] == "crosses"
    assert crossing["distance_m"] == 0

    beside = Image.new("RGBA", (40, 60), (0, 0, 0, 0))
    # Linia około 3 m na prawo od działki: bounds x od -10, 1 px = 1 m, działka kończy się na x=20 → px 30.
    for y in range(10, 50):
        beside.putpixel((33, y), (0, 0, 255, 255))
    boundary = classify_layer_image(beside, parcel, bounds)
    assert boundary["status"] == "boundary"

    empty = Image.new("RGBA", (40, 60), (0, 0, 0, 0))
    none = classify_layer_image(empty, parcel, bounds)
    assert none["status"] == "none"


def test_verdict_mentions_power_crossing_and_available_media():
    report = {
        "road": {"direct_public_road_access": True},
        "soil": {"has_protected_soil_1_3": False},
        "flood": {"value": False},
        "natura": {"value": False},
        "plan_ogolny": {"in_ouz": True},
        "subdivision": {"status": "ok", "plots": 3},
        "utilities": {
            "gesut": {
                "available": True,
                "networks": {
                    "power": {"status": "crosses"},
                    "water": {"status": "boundary"},
                    "gas": {"status": "crosses"},
                },
            }
        },
    }
    verdict = parcel_verdict(report)
    assert "strefa ochronna" in verdict["reason"]
    assert "wodociąg" in verdict["reason"]
    assert "gaz" in verdict["reason"]
