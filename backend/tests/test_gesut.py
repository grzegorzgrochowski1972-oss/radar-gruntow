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
    assert "strefa kontrolowana" in verdict["reason"]
    assert "służebność przesyłu" in verdict["reason"]


def test_kiut_getmap_retries_before_failing(monkeypatch):
    import httpx
    from app import gesut

    calls = {"n": 0}

    class FakeResponse:
        status_code = 200
        headers = {"content-type": "image/png"}
        content = b""

        def raise_for_status(self):
            return None

    class FakeClient:
        def get(self, url, params=None, timeout=None):
            calls["n"] += 1
            if calls["n"] < 3:
                raise httpx.ConnectError("chwilowy brak")
            image = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
            buf = __import__("io").BytesIO()
            image.save(buf, format="PNG")
            FakeResponse.content = buf.getvalue()
            return FakeResponse()

    monkeypatch.setattr(gesut.time, "sleep", lambda _seconds: None)
    image = gesut._get_map(FakeClient(), "przewod_gazowy", (0, 0, 8, 8), 8, 8)
    assert calls["n"] == 3
    assert image is not None
