"""Orientacyjny podział, rachunek flipa i werdykt.

To nie jest projekt geodezyjny ani operat szacunkowy. Gdy kształt jest zbyt
wąski albo brakuje geometrii, funkcje nie zgadują liczby działek.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, ROUND_HALF_UP

from app.valuation import DISCLAIMER, OPPORTUNITY_DISCOUNT_PCT, meets_discount_threshold

TARGET_MIN_M2 = 1000
TARGET_MAX_M2 = 1200
TARGET_M2 = 1100
ROAD_MIN_M = 5.0
ROAD_MAX_M = 8.0
ROAD_WIDTH_M = 6.5
MIN_WIDTH_M = 22.0
MIN_DEPTH_M = 25.0
MAX_DEPTH_M = 55.0
MIN_FRONTAGE_M = 20.0
MAX_FRONTAGE_M = 55.0
MIN_PLOTS = 2
MAX_ROAD_SHARE = 0.40
MIN_RECT_FILL = 0.45
INTERNAL_ROAD_MIN_WIDTH_M = 40.0

ASSUMPTIONS = [
    "Docelowa działka: 1000–1200 m². Liczba działek wynika z 1100 m², czyli ze środka tego przedziału.",
    "Droga wewnętrzna: 6,5 m szerokości, czyli środek przedziału 5–8 m. Jest doliczana, gdy węższy bok ma co najmniej 40 m.",
    "Udział drogi to pole pasa drogowego podzielone przez powierzchnię działki. Przy jednym rzędzie węższym niż 40 m przyjmowany jest dojazd z drogi zewnętrznej i udział drogi 0.",
    "To orientacyjny szacunek z geometrii i powierzchni, nie projekt geodezyjny i nie podział w terenie.",
]

_BLOCKING_SPLIT = {
    "za_waska",
    "za_mala",
    "brak_sensownego_podzialu",
    "ksztalt_nieregularny",
}
_AREA_STOPWORDS = {
    "powiat",
    "powiatu",
    "gmina",
    "gminy",
    "gminie",
    "wojewodztwo",
    "województwo",
    "wojewodztwa",
    "województwa",
    "miasto",
    "miasta",
    "obszar",
    "okolice",
    "okolicach",
}


def estimate_subdivision_for_zoning(
    area_m2: float | None,
    min_width_m: float | None,
    max_length_m: float | None,
    zoning: dict | None = None,
) -> dict:
    """Przy znanym podziale stref liczy działki budowlane tylko z części budowlanej."""
    zoning = zoning or {}
    if not zoning.get("available") or not zoning.get("split"):
        result = estimate_subdivision(area_m2, min_width_m, max_length_m)
        result["scope"] = "cala_dzialka"
        return result
    building_area = zoning.get("building_m2")
    shape = zoning.get("building_shape") or {}
    width = shape.get("min_width_m") if shape.get("min_width_m") is not None else min_width_m
    length = shape.get("max_length_m") if shape.get("max_length_m") is not None else max_length_m
    result = estimate_subdivision(building_area, width, length)
    farm = zoning.get("agricultural_m2") or 0
    road = zoning.get("road_m2") or 0
    result["scope"] = "strefa_budowlana"
    result["building_area_m2"] = None if building_area is None else round(float(building_area), 1)
    result["agricultural_area_m2"] = round(float(farm), 1)
    result["zoning_road_m2"] = round(float(road), 1)
    result["whole_parcel_area_m2"] = None if area_m2 is None else round(float(area_m2), 1)
    extra = (
        f" Podział jest liczony tylko ze strefy budowlanej ({_pl_number(float(building_area or 0), 0)} m²). "
        f"Część rolna/niebudowlana ({_pl_number(float(farm), 0)} m²) zostaje osobno. "
        f"Pas drogowy ze stref ({_pl_number(float(road), 0)} m²) nie wchodzi do działek budowlanych."
    )
    result["note"] = ((result.get("note") or "") + extra).strip()
    assumptions = list(result.get("assumptions") or [])
    assumptions.append(
        "Przy mieszanym planie liczba działek 1000–1200 m² dotyczy wyłącznie części budowlanej."
    )
    result["assumptions"] = assumptions
    return result


def estimate_subdivision(
    area_m2: float | None,
    min_width_m: float | None,
    max_length_m: float | None,
) -> dict:
    """Ile działek około 1000–1200 m² mieści się po odjęciu drogi wewnętrznej."""
    base = {
        "target_min_m2": TARGET_MIN_M2,
        "target_max_m2": TARGET_MAX_M2,
        "target_m2": TARGET_M2,
        "road_width_m": ROAD_WIDTH_M,
        "road_width_min_m": ROAD_MIN_M,
        "road_width_max_m": ROAD_MAX_M,
        "area_m2": None if area_m2 is None else round(float(area_m2), 1),
        "min_width_m": None if min_width_m is None else round(float(min_width_m), 1),
        "max_length_m": None if max_length_m is None else round(float(max_length_m), 1),
        "plots": None,
        "road_area_m2": None,
        "road_share_pct": None,
        "layout": None,
        "rows": None,
        "plot_depth_m": None,
        "plot_frontage_m": None,
        "assumptions": list(ASSUMPTIONS),
    }
    if (
        area_m2 is None
        or min_width_m is None
        or max_length_m is None
        or area_m2 <= 0
        or min_width_m <= 0
        or max_length_m <= 0
    ):
        return {
            **base,
            "status": "brak_danych",
            "note": "Brak powierzchni albo szerokości z geometrii. Liczba działek nie jest szacowana.",
        }
    area = float(area_m2)
    width = float(min_width_m)
    length = float(max_length_m)
    if width < MIN_WIDTH_M:
        return {
            **base,
            "status": "za_waska",
            "note": (
                f"Węższy bok ma {_pl_number(width, 1)} m. To zbyt wąsko na działki budowlane "
                "po około 1000–1200 m². Liczba nie jest szacowana."
            ),
        }
    if area < TARGET_MIN_M2:
        return {
            **base,
            "status": "za_mala",
            "note": (
                f"Powierzchnia {_pl_number(area, 0)} m² jest mniejsza niż około 1000 m². "
                "Nie ma z czego wydzielić takiej działki."
            ),
        }
    rectangle = width * length
    if rectangle <= 0 or area / rectangle < MIN_RECT_FILL:
        return {
            **base,
            "status": "ksztalt_nieregularny",
            "note": (
                "Prostokąt opisany na działce jest dużo większy niż jej powierzchnia. "
                "Kształt jest zbyt nieregularny, więc liczba działek nie jest szacowana."
            ),
        }

    external = _external_row(area, width, length)
    internal = _internal_road(area, width, length, rectangle)
    if width >= INTERNAL_ROAD_MIN_WIDTH_M and internal is not None:
        chosen = internal
    elif external is not None:
        chosen = external
    elif internal is not None:
        chosen = internal
    else:
        return {
            **base,
            "status": "brak_sensownego_podzialu",
            "note": (
                "Z tej szerokości i powierzchni nie wychodzą co najmniej dwie działki "
                "po około 1000–1200 m². Liczba nie jest podawana na siłę."
            ),
        }
    share = 0.0 if area <= 0 else chosen["road_area_m2"] / area * 100
    return {
        **base,
        "status": "ok",
        "plots": chosen["plots"],
        "road_area_m2": round(chosen["road_area_m2"], 1),
        "road_share_pct": round(share, 1),
        "layout": chosen["layout"],
        "rows": chosen["rows"],
        "plot_depth_m": round(chosen["depth_m"], 1),
        "plot_frontage_m": round(chosen["frontage_m"], 1),
        "note": chosen["note"],
    }


def flip_account(
    *,
    purchase_pln: float | None,
    subdivision: dict | None,
    median_per_m2: float | None,
    valuation_ready: bool,
    costs_pln: float | None = 0,
    zoning: dict | None = None,
    building_rate_per_m2: float | None = None,
    agricultural_rate_per_m2: float | None = None,
    building_rate_source: str | None = None,
    agricultural_rate_source: str | None = None,
    building_rcn: dict | None = None,
    agricultural_rcn: dict | None = None,
) -> dict:
    """Porównanie ceny zakupu z wartością wydzielonych działek liczoną stawką RCN."""
    subdivision = subdivision or {}
    zoning = zoning or {}
    if zoning.get("available") and zoning.get("split"):
        return _mixed_flip_account(
            purchase_pln=purchase_pln,
            subdivision=subdivision,
            costs_pln=costs_pln,
            zoning=zoning,
            building_rate_per_m2=building_rate_per_m2,
            agricultural_rate_per_m2=agricultural_rate_per_m2,
            building_rate_source=building_rate_source,
            agricultural_rate_source=agricultural_rate_source,
            building_rcn=building_rcn,
            agricultural_rcn=agricultural_rcn,
            fallback_median=median_per_m2,
            fallback_ready=valuation_ready,
        )
    costs = Decimal("0")
    if costs_pln is not None and Decimal(str(costs_pln)) > 0:
        costs = Decimal(str(costs_pln))
    result = {
        "purchase_pln": None if purchase_pln is None else _money(Decimal(str(purchase_pln))),
        "plots": None,
        "target_m2": subdivision.get("target_m2") or TARGET_M2,
        "median_per_m2": None if median_per_m2 is None else _money(Decimal(str(median_per_m2))),
        "gross_value_pln": None,
        "costs_pln": _money(costs),
        "costs_included": costs > 0,
        "margin_pln": None,
        "margin_pct": None,
        "ready": False,
        "basis": None,
        "costs_note": _costs_note(costs),
        "disclaimer": DISCLAIMER,
        "layout_note": _layout_note(subdivision),
        "reason": None,
        "mixed": False,
    }
    plots = subdivision.get("plots") if subdivision.get("status") == "ok" else None
    result["plots"] = plots
    if not valuation_ready or median_per_m2 is None or Decimal(str(median_per_m2)) <= 0:
        result["median_per_m2"] = None
        result["reason"] = (
            "Mediany RCN nie da się użyć: potrzeba co najmniej 3 porównywalnych transakcji "
            "i powierzchni. Marża nie jest pokazywana jako liczba."
        )
        return result
    if plots is None or plots < 1:
        result["reason"] = "Bez liczby działek z symulatora wartość po podziale ani marża nie są liczone."
        return result
    median = Decimal(str(median_per_m2))
    target = Decimal(str(result["target_m2"]))
    gross = median * Decimal(plots) * target
    result["gross_value_pln"] = _whole_zloty(gross)
    result["basis"] = (
        f"Wartość wydzielonych działek = {plots} × {_pl_number(float(target), 0)} m² "
        f"× mediana RCN z tej karty ({_pl_number(float(median), 2)} zł/m²). "
        "Ta mediana dotyczy gruntów niezabudowanych w okolicy, nie cen ogłoszeń działek budowlanych. "
        "Stawki transakcyjne nie są wymyślane."
    )
    if purchase_pln is None or Decimal(str(purchase_pln)) <= 0:
        result["purchase_pln"] = None
        result["reason"] = (
            "Nie ma ceny zakupu ani zapisanej ceny ofertowej. Marża w złotych i procentach "
            "zostanie pokazana, gdy obie strony porównania będą znane."
        )
        return result
    purchase = Decimal(str(purchase_pln))
    margin = gross - costs - purchase
    percent = (margin / purchase) * Decimal(100)
    result["purchase_pln"] = _money(purchase)
    result["margin_pln"] = _whole_zloty(margin)
    result["margin_pct"] = float(percent.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    result["ready"] = True
    result["reason"] = None
    return result


def resolve_zone_rates(
    *,
    zoning: dict | None,
    building_rcn: dict | None,
    agricultural_rcn: dict | None,
    building_rate_override: float | None = None,
    agricultural_rate_override: float | None = None,
) -> dict:
    """Stawka użytkownika wygrywa. RCN tylko przy >= 3 transakcjach. Nic nie wymyślam."""
    zoning = zoning or {}
    building = _rate_choice(building_rate_override, building_rcn, "budowlanej")
    agricultural = _rate_choice(agricultural_rate_override, agricultural_rcn, "rolnej")
    return {
        "building_rate_per_m2": building["rate"],
        "building_rate_source": building["source"],
        "building_rate_label": building["label"],
        "agricultural_rate_per_m2": agricultural["rate"],
        "agricultural_rate_source": agricultural["source"],
        "agricultural_rate_label": agricultural["label"],
        "split": bool(zoning.get("available") and zoning.get("split")),
    }


def _rate_choice(override: float | None, rcn: dict | None, label: str) -> dict:
    if override is not None and float(override) > 0:
        return {
            "rate": float(override),
            "source": "user",
            "label": f"stawka części {label} wpisana ręcznie",
        }
    rcn = rcn or {}
    if rcn.get("ready") and rcn.get("median_per_m2"):
        return {
            "rate": float(rcn["median_per_m2"]),
            "source": "rcn",
            "label": f"mediana RCN części {label} ({int(rcn.get('n') or 0)} {_trans_word(int(rcn.get('n') or 0))})",
        }
    return {
        "rate": None,
        "source": None,
        "label": f"brak stawki części {label}: RCN nie ma 3 porównywalnych transakcji i nie wpisano stawki",
    }


def _mixed_flip_account(
    *,
    purchase_pln: float | None,
    subdivision: dict,
    costs_pln: float | None,
    zoning: dict,
    building_rate_per_m2: float | None,
    agricultural_rate_per_m2: float | None,
    building_rate_source: str | None,
    agricultural_rate_source: str | None,
    building_rcn: dict | None,
    agricultural_rcn: dict | None,
    fallback_median: float | None,
    fallback_ready: bool,
) -> dict:
    rates = resolve_zone_rates(
        zoning=zoning,
        building_rcn=building_rcn,
        agricultural_rcn=agricultural_rcn,
        building_rate_override=building_rate_per_m2,
        agricultural_rate_override=agricultural_rate_per_m2,
    )
    if building_rate_source:
        rates["building_rate_source"] = building_rate_source
    if agricultural_rate_source:
        rates["agricultural_rate_source"] = agricultural_rate_source
    costs = Decimal("0")
    if costs_pln is not None and Decimal(str(costs_pln)) > 0:
        costs = Decimal(str(costs_pln))
    plots = subdivision.get("plots") if subdivision.get("status") == "ok" else None
    target = Decimal(str(subdivision.get("target_m2") or TARGET_M2))
    farm_area = Decimal(str(zoning.get("agricultural_m2") or 0))
    building_rate = rates["building_rate_per_m2"]
    farm_rate = rates["agricultural_rate_per_m2"]
    result = {
        "purchase_pln": None if purchase_pln is None else _money(Decimal(str(purchase_pln))),
        "plots": plots,
        "target_m2": float(target),
        "median_per_m2": None if building_rate is None else _money(Decimal(str(building_rate))),
        "gross_value_pln": None,
        "costs_pln": _money(costs),
        "costs_included": costs > 0,
        "margin_pln": None,
        "margin_pct": None,
        "ready": False,
        "basis": None,
        "costs_note": _costs_note(costs),
        "disclaimer": DISCLAIMER,
        "layout_note": _layout_note(subdivision),
        "reason": None,
        "mixed": True,
        "building_area_m2": zoning.get("building_m2"),
        "agricultural_area_m2": zoning.get("agricultural_m2"),
        "road_area_m2": zoning.get("road_m2"),
        "building_rate_per_m2": building_rate,
        "agricultural_rate_per_m2": farm_rate,
        "building_rate_source": rates["building_rate_source"],
        "agricultural_rate_source": rates["agricultural_rate_source"],
        "building_rate_label": rates["building_rate_label"],
        "agricultural_rate_label": rates["agricultural_rate_label"],
        "building_value_pln": None,
        "agricultural_value_pln": None,
        "parts": [],
    }
    missing = []
    building_value = None
    if plots is None or plots < 1:
        missing.append("symulator nie podał liczby działek budowlanych")
    elif building_rate is None:
        missing.append("brak stawki dla części budowlanej")
    else:
        building_value = Decimal(str(building_rate)) * Decimal(plots) * target
        result["building_value_pln"] = _whole_zloty(building_value)
    farm_value = None
    if farm_area > 0:
        if farm_rate is None:
            missing.append("brak stawki dla części rolnej")
        else:
            farm_value = Decimal(str(farm_rate)) * farm_area
            result["agricultural_value_pln"] = _whole_zloty(farm_value)
    result["parts"] = [
        {
            "id": "building",
            "label": "część budowlana",
            "area_m2": zoning.get("building_m2"),
            "plots": plots,
            "rate_per_m2": building_rate,
            "rate_source": rates["building_rate_source"],
            "rate_label": rates["building_rate_label"],
            "value_pln": result["building_value_pln"],
        },
        {
            "id": "agricultural",
            "label": "część rolna / niebudowlana",
            "area_m2": zoning.get("agricultural_m2"),
            "plots": None,
            "rate_per_m2": farm_rate,
            "rate_source": rates["agricultural_rate_source"],
            "rate_label": rates["agricultural_rate_label"],
            "value_pln": result["agricultural_value_pln"],
        },
        {
            "id": "road",
            "label": "pas drogowy (poza działkami budowlanymi)",
            "area_m2": zoning.get("road_m2"),
            "plots": None,
            "rate_per_m2": None,
            "rate_source": None,
            "rate_label": "pas drogowy nie jest wyceniany osobno",
            "value_pln": 0,
        },
    ]
    if missing:
        result["reason"] = (
            "Łączna wartość ani marża nie są liczone: " + "; ".join(missing) + ". "
            "Stawki nie są wymyślane — potrzebna jest mediana RCN z co najmniej 3 transakcji albo stawka wpisana ręcznie."
        )
        if building_value is not None or farm_value is not None:
            partial = (building_value or Decimal(0)) + (farm_value or Decimal(0))
            result["gross_value_pln"] = _whole_zloty(partial)
            result["basis"] = "Pokazywane są tylko wycenione części. Łączna marża nie jest liczona, dopóki brakuje stawki."
        return result
    gross = (building_value or Decimal(0)) + (farm_value or Decimal(0))
    result["gross_value_pln"] = _whole_zloty(gross)
    result["basis"] = (
        f"Część budowlana: {plots} × {_pl_number(float(target), 0)} m² × "
        f"{_pl_number(float(building_rate), 2)} zł/m² ({rates['building_rate_label']}). "
        f"Część rolna: {_pl_number(float(farm_area), 0)} m² × "
        f"{_pl_number(float(farm_rate or 0), 2)} zł/m² ({rates['agricultural_rate_label']}). "
        "Pas drogowy nie wchodzi do wartości działek budowlanych. Stawki nie są wymyślane."
    )
    if purchase_pln is None or Decimal(str(purchase_pln)) <= 0:
        result["purchase_pln"] = None
        result["reason"] = (
            "Nie ma ceny zakupu ani zapisanej ceny ofertowej. Marża w złotych i procentach "
            "zostanie pokazana, gdy obie strony porównania będą znane."
        )
        return result
    purchase = Decimal(str(purchase_pln))
    margin = gross - costs - purchase
    percent = (margin / purchase) * Decimal(100)
    result["purchase_pln"] = _money(purchase)
    result["margin_pln"] = _whole_zloty(margin)
    result["margin_pct"] = float(percent.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    result["ready"] = True
    result["reason"] = None
    return result


def _utility_sentence(report: dict) -> str:
    gesut = ((report.get("utilities") or {}).get("gesut") or {})
    if not gesut.get("available"):
        return ""
    networks = gesut.get("networks") or {}
    bits = []
    power = networks.get("power") or {}
    if power.get("status") == "crosses":
        bits.append(
            "Przewód elektroenergetyczny przecina działkę, więc prawdopodobna jest strefa ochronna i ograniczenia zabudowy."
        )
    gas = networks.get("gas") or {}
    if gas.get("status") == "crosses":
        bits.append(
            "Gazociąg przecina działkę, więc prawdopodobna jest strefa kontrolowana; może być potrzebne przełożenie przewodu albo służebność przesyłu."
        )
    media = []
    for key, label in (("water", "wodociąg"), ("gas", "gaz"), ("power", "prąd")):
        status = (networks.get(key) or {}).get("status")
        if status in {"crosses", "boundary"}:
            media.append(label)
    if media:
        bits.append("Media przy działce albo na niej: " + ", ".join(media) + ".")
    return " ".join(bits)


def parcel_verdict(report: dict, *, price_below_median: bool | None = None) -> dict:
    """Jedna ocena. Nieznanego planu ogólnego nie traktuje jako wyniku."""
    road = (report.get("road") or {}).get("direct_public_road_access")
    soil = (report.get("soil") or {}).get("has_protected_soil_1_3")
    flood = (report.get("flood") or {}).get("value")
    natura = (report.get("natura") or {}).get("value")
    in_ouz = (report.get("plan_ogolny") or {}).get("in_ouz")
    subdivision = report.get("subdivision") or {}
    status = subdivision.get("status")
    plots = subdivision.get("plots")
    blockers: list[str] = []
    if soil is True:
        blockers.append("jest chroniona gleba klas I–III")
    if natura is True:
        blockers.append("działka leży w Natura 2000")
    if flood is True:
        blockers.append("próbka ISOK wpada w strefę zalewową")
    if road is False:
        blockers.append("w danych OSM nie ma styku z drogą publiczną")
    if status in _BLOCKING_SPLIT:
        blockers.append("nie widać sensownego podziału na działki po około 1000–1200 m²")
    plan_sentence = _plan_sentence(in_ouz)
    utility_sentence = _utility_sentence(report)
    if blockers:
        return _verdict(
            "odpusc",
            f"Nie nadaje się do podziału: {_join(blockers)}. {plan_sentence} {utility_sentence} To nie jest decyzja o warunkach zabudowy.",
        )

    gaps: list[str] = []
    if road is None:
        gaps.append("dojazd do drogi publicznej nie jest potwierdzony")
    if soil is None:
        gaps.append("klasy gleby nie sprawdzono")
    if flood is None:
        gaps.append("strefy zalewowej nie sprawdzono")
    if natura is None:
        gaps.append("Natury 2000 nie sprawdzono")
    if status in {None, "", "brak_danych"}:
        gaps.append("symulator podziału nie ma geometrii albo powierzchni")
    elif status != "ok" or not isinstance(plots, int) or plots < MIN_PLOTS:
        gaps.append("symulator nie wskazuje co najmniej dwóch działek")
    if in_ouz is False:
        gaps.append("usługa planów ogólnych pokazuje punkt poza obszarem uzupełnienia zabudowy")
    if price_below_median is False:
        gaps.append("cena ofertowa nie jest wyraźnie poniżej mediany RCN")

    suitable = (
        road is True
        and soil is False
        and flood is False
        and natura is False
        and status == "ok"
        and isinstance(plots, int)
        and plots >= MIN_PLOTS
        and price_below_median is not False
        and in_ouz is not False
    )
    if suitable:
        if price_below_median is True:
            price_bit = " Cena ofertowa jest wyraźnie poniżej mediany RCN."
        else:
            price_bit = " Ceny ofertowej nie podano, więc nie porównano jej z medianą RCN."
        count = _plots_phrase(plots)
        return _verdict(
            "nadaje_sie",
            (
                f"Kształt mieści orientacyjnie {count}, jest styk z drogą i nie widać gleby I–III, "
                f"strefy zalewowej ani Natury 2000.{price_bit} {plan_sentence}"
                + (f" {utility_sentence}" if utility_sentence else "")
                + ("" if "warunk" in plan_sentence else " To nie jest decyzja o warunkach zabudowy.")
            ),
        )
    if not gaps:
        gaps.append("brakuje pełnego obrazu do jednoznacznej oceny")
    price_bit = ""
    if price_below_median is True:
        price_bit = " Cena ofertowa jest wyraźnie poniżej mediany RCN, ale nie zasłania braków powyżej."
    return _verdict(
        "sprawdz",
        f"Wymaga sprawdzenia: {_join(gaps)}.{price_bit} {plan_sentence} {utility_sentence} To nie jest decyzja o warunkach zabudowy.",
    )


def verdict_for_price(report: dict, comparison: dict | None) -> dict:
    """Werdykt karty. Próg „wyraźnie poniżej” to 30%, ten sam co okazja na karcie."""
    below = None
    if comparison and comparison.get("comparable") and comparison.get("discount_pct") is not None:
        below = meets_discount_threshold(comparison.get("discount_pct"), OPPORTUNITY_DISCOUNT_PCT)
    return parcel_verdict(report, price_below_median=below)


def flip_gate_reason(report: dict) -> str | None:
    """Dlaczego alert flippera nie wychodzi. None znaczy, że warunki da się uznać za spełnione.

    Sensowny podział jest wymagany tylko wtedy, gdy symulator go policzył.
    Brak geometrii sam z siebie alertu nie blokuje.
    """
    road = (report.get("road") or {}).get("direct_public_road_access")
    if road is not True:
        return "Nie potwierdzono dostępu do drogi publicznej."
    soil = (report.get("soil") or {}).get("has_protected_soil_1_3")
    if soil is not False:
        return "Nie potwierdzono braku chronionej gleby klas I–III."
    flood = (report.get("flood") or {}).get("value")
    if flood is not False:
        return "Nie potwierdzono, że działka jest poza strefą zalewową."
    natura = (report.get("natura") or {}).get("value")
    if natura is not False:
        return "Nie potwierdzono, że działka jest poza Natura 2000."
    status = (report.get("subdivision") or {}).get("status")
    plots = (report.get("subdivision") or {}).get("plots")
    if status in {None, "", "brak_danych"}:
        return None
    if status == "ok" and isinstance(plots, int) and plots >= MIN_PLOTS:
        return None
    return "Symulator nie wskazuje sensownego podziału."


def subscriber_area_matches(area_label: str | None, report: dict) -> bool:
    """Pusty obszar nie wyklucza. Wpisany musi pasować do powiatu, gminy albo obrębu."""
    label = _norm(area_label)
    if not label:
        return True
    fields = [
        report.get("voivodeship"),
        report.get("county"),
        report.get("commune"),
        report.get("precinct"),
    ]
    norms = [_norm(field) for field in fields if field]
    blob = " ".join(norms)
    if not blob:
        return False
    if label in blob or any(field and field in label for field in norms):
        return True
    label_tokens = _place_tokens(label)
    field_tokens = _place_tokens(blob)
    return any(_place_token_match(left, right) for left in label_tokens for right in field_tokens)


def _external_row(area: float, width: float, length: float) -> dict | None:
    if not 25 <= width <= 50:
        return None
    frontage = TARGET_M2 / width
    if not MIN_FRONTAGE_M <= frontage <= MAX_FRONTAGE_M:
        return None
    plots = min(int(length // frontage), int(area // TARGET_M2))
    if plots < MIN_PLOTS:
        return None
    return {
        "plots": plots,
        "road_area_m2": 0.0,
        "layout": "jeden_rzad_bez_drogi",
        "rows": 1,
        "depth_m": width,
        "frontage_m": frontage,
        "note": (
            "Węższy bok mieści jeden rząd działek przy drodze zewnętrznej, więc droga wewnętrzna "
            "nie jest doliczana. Jeśli dojazd jest tylko od węższego boku, ten szacunek jest "
            "zbyt optymistyczny."
        ),
    }


def _internal_road(area: float, width: float, length: float, rectangle: float) -> dict | None:
    fill = min(1.0, area / rectangle)
    effective_length = length * fill
    best = None
    for rows in range(1, 7):
        roads = max(1, (rows + 1) // 2)
        road_strip = roads * ROAD_WIDTH_M
        if road_strip >= width:
            continue
        depth = (width - road_strip) / rows
        if not MIN_DEPTH_M <= depth <= MAX_DEPTH_M:
            continue
        frontage = TARGET_M2 / depth
        if not MIN_FRONTAGE_M <= frontage <= MAX_FRONTAGE_M:
            continue
        road_area = road_strip * effective_length
        if road_area <= 0 or road_area >= area * MAX_ROAD_SHARE:
            continue
        net = area - road_area
        by_area = int(net // TARGET_M2)
        by_front = int(rows * (effective_length // frontage))
        plots = min(by_area, by_front)
        if plots < MIN_PLOTS:
            continue
        candidate = {
            "plots": plots,
            "road_area_m2": road_area,
            "layout": "droga_wewnetrzna",
            "rows": rows,
            "depth_m": depth,
            "frontage_m": frontage,
            "note": (
                f"Układ obejmuje {roads} {_road_phrase(roads)} o szerokości 6,5 m wzdłuż dłuższego boku "
                f"i {rows} {_row_phrase(rows)} działek. Długość pasa jest skracana, gdy rzeczywista "
                "powierzchnia jest mniejsza niż prostokąt opisany."
            ),
        }
        rank = (plots, -road_area)
        if best is None or rank > best[0]:
            best = (rank, candidate)
    return None if best is None else best[1]


VERDICT_LABELS = {
    "nadaje_sie": "Nadaje się do podziału",
    "sprawdz": "wymaga sprawdzenia",
    "odpusc": "Nie nadaje się do podziału",
}


def refresh_verdict_wording(verdict: dict | None) -> dict | None:
    """Starsze karty mogą mieć poprzednią etykietę. Kod werdyktu zostaje bez zmian."""
    if not isinstance(verdict, dict):
        return verdict
    updated = dict(verdict)
    code = updated.get("code")
    if code in VERDICT_LABELS:
        updated["label"] = VERDICT_LABELS[code]
    label = str(updated.get("label") or "")
    updated["label"] = (
        label.replace("nadaje się pod podział", "Nadaje się do podziału")
        .replace("nie nadaje się pod podział", "Nie nadaje się do podziału")
        .replace("Lepiej odpuścić", "Nie nadaje się do podziału")
        .replace("lepiej odpuścić", "Nie nadaje się do podziału")
        .replace("pod podział", "do podziału")
    )
    reason = str(updated.get("reason") or "")
    updated["reason"] = (
        reason.replace("Lepiej odpuścić", "Nie nadaje się do podziału")
        .replace("lepiej odpuścić", "nie nadaje się do podziału")
        .replace("Nie nadaje się pod podział", "Nie nadaje się do podziału")
        .replace("nie nadaje się pod podział", "nie nadaje się do podziału")
        .replace("pod podział", "do podziału")
    )
    return updated


def _verdict(code: str, reason: str) -> dict:
    return {"code": code, "label": VERDICT_LABELS[code], "reason": reason}


def _plan_sentence(in_ouz: bool | None) -> str:
    if in_ouz is True:
        return (
            "Punkt środkowy jest w obszarze uzupełnienia zabudowy. "
            "To nie oznacza, że działka dostanie warunki zabudowy."
        )
    if in_ouz is False:
        return "Ten wynik nie jest traktowany jako odmowa warunków zabudowy."
    return "Planu ogólnego i obszaru uzupełnienia zabudowy nie sprawdzono."


def _join(parts: list[str]) -> str:
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} i {parts[1]}"
    return ", ".join(parts[:-1]) + " i " + parts[-1]


def _plots_phrase(count: int) -> str:
    return f"{count} {_plural(count, 'działkę', 'działki', 'działek')}"


def _row_phrase(count: int) -> str:
    return _plural(count, "rząd", "rzędy", "rzędów")


def _road_phrase(count: int) -> str:
    return _plural(count, "drogę wewnętrzną", "drogi wewnętrzne", "dróg wewnętrznych")


def _trans_word(count: int) -> str:
    return _plural(count, "transakcja", "transakcje", "transakcji")


def _plural(count: int, one: str, few: str, many: str) -> str:
    n10 = count % 10
    n100 = count % 100
    if count == 1:
        return one
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return few
    return many


def _layout_note(subdivision: dict) -> str | None:
    if subdivision.get("layout") != "jeden_rzad_bez_drogi":
        return None
    return (
        "Symulator nie doliczył drogi wewnętrznej, bo węższy bok mieści jeden rząd przy drodze zewnętrznej. "
        "Jeśli dojazd jest tylko od czoła, działek będzie mniej i ta marża spadnie."
    )


def _costs_note(costs: Decimal) -> str:
    if costs > 0:
        return (
            f"Odjęto {_pl_number(float(costs), 0)} zł wpisane jako koszty geodety, drogi, "
            "notariusza i odrolnienia. To założenie z formularza, nie wycena tych prac."
        )
    return "Koszty geodety, drogi, notariusza i odrolnienia nie są odjęte."


def _money(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _whole_zloty(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _pl_number(value: float, digits: int) -> str:
    if digits == 0:
        rounded = int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return f"{rounded:,}".replace(",", " ")
    quant = Decimal("1") if digits == 0 else Decimal("0." + "0" * (digits - 1) + "1")
    text = f"{Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP):.{digits}f}"
    whole, frac = text.split(".")
    whole = f"{int(whole):,}".replace(",", " ")
    return f"{whole},{frac}"


def _norm(value: str | None) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.lower().replace("ł", "l")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _place_tokens(value: str) -> list[str]:
    return [token for token in value.split() if token not in _AREA_STOPWORDS and len(token) >= 4]


def _place_token_match(left: str, right: str) -> bool:
    if left == right:
        return True
    if len(left) >= 6 and len(right) >= 6 and left[:6] == right[:6]:
        return True
    shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
    return len(shorter) >= 6 and longer.startswith(shorter)

