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
    "Docelowa działka: 1000–1200 m². Liczbę liczę od 1100 m², czyli od środka tego przedziału.",
    "Droga wewnętrzna: 6,5 m szerokości, czyli środek przedziału 5–8 m. Doliczam ją, gdy węższy bok ma co najmniej 40 m.",
    "Udział drogi to pole pasa drogowego podzielone przez powierzchnię działki. Przy jednym rzędzie węższym niż 40 m przyjmuję dojazd z drogi zewnętrznej i udział drogi 0.",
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
            "note": "Brak powierzchni albo szerokości z geometrii. Nie szacuję liczby działek.",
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
                "po około 1000–1200 m². Nie szacuję liczby."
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
                "Kształt jest zbyt nieregularny, więc nie szacuję liczby działek."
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
                "po około 1000–1200 m². Nie podaję liczby na siłę."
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
) -> dict:
    """Porównanie ceny zakupu z wartością wydzielonych działek liczoną stawką RCN."""
    subdivision = subdivision or {}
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
    }
    plots = subdivision.get("plots") if subdivision.get("status") == "ok" else None
    result["plots"] = plots
    if not valuation_ready or median_per_m2 is None or Decimal(str(median_per_m2)) <= 0:
        result["median_per_m2"] = None
        result["reason"] = (
            "Mediany RCN nie da się użyć: potrzeba co najmniej 3 porównywalnych transakcji "
            "i powierzchni. Nie pokazuję marży jako liczby."
        )
        return result
    if plots is None or plots < 1:
        result["reason"] = "Bez liczby działek z symulatora nie liczę wartości po podziale ani marży."
        return result
    median = Decimal(str(median_per_m2))
    target = Decimal(str(result["target_m2"]))
    gross = median * Decimal(plots) * target
    result["gross_value_pln"] = _whole_zloty(gross)
    result["basis"] = (
        f"Wartość wydzielonych działek = {plots} × {_pl_number(float(target), 0)} m² "
        f"× mediana RCN z tej karty ({_pl_number(float(median), 2)} zł/m²). "
        "Ta mediana dotyczy gruntów niezabudowanych w okolicy, nie cen ogłoszeń działek budowlanych. "
        "Nie wymyślam stawek transakcyjnych."
    )
    if purchase_pln is None or Decimal(str(purchase_pln)) <= 0:
        result["purchase_pln"] = None
        result["reason"] = (
            "Nie ma ceny zakupu ani zapisanej ceny ofertowej. Marżę w złotych i procentach "
            "pokażę, gdy obie strony porównania będą znane."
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
    if blockers:
        return _verdict(
            "odpusc",
            f"Lepiej odpuścić: {_join(blockers)}. {plan_sentence} To nie jest decyzja o warunkach zabudowy.",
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
            price_bit = (
                " Ceny ofertowej nie porównuję, bo jej nie ma albo mediany RCN nie da się policzyć."
            )
        count = _plots_phrase(plots)
        return _verdict(
            "nadaje_sie",
            (
                f"Kształt mieści orientacyjnie {count}, jest styk z drogą i nie widać gleby I–III, "
                f"strefy zalewowej ani Natury 2000.{price_bit} {plan_sentence} "
                "To nie jest decyzja o warunkach zabudowy."
            ),
        )
    if not gaps:
        gaps.append("brakuje pełnego obrazu do jednoznacznej oceny")
    price_bit = ""
    if price_below_median is True:
        price_bit = " Cena ofertowa jest wyraźnie poniżej mediany RCN, ale nie zasłania braków powyżej."
    return _verdict(
        "sprawdz",
        f"Wymaga sprawdzenia: {_join(gaps)}.{price_bit} {plan_sentence} To nie jest decyzja o warunkach zabudowy.",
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
            "Węższy bok mieści jeden rząd działek przy drodze zewnętrznej, więc nie doliczam "
            "drogi wewnętrznej. Jeśli dojazd jest tylko od węższego boku, ten szacunek jest "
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
                f"Przyjmuję {roads} {_road_phrase(roads)} o szerokości 6,5 m wzdłuż dłuższego boku "
                f"i {rows} {_row_phrase(rows)} działek. Długość pasa skracam, gdy rzeczywista "
                "powierzchnia jest mniejsza niż prostokąt opisany."
            ),
        }
        rank = (plots, -road_area)
        if best is None or rank > best[0]:
            best = (rank, candidate)
    return None if best is None else best[1]


def _verdict(code: str, reason: str) -> dict:
    labels = {
        "nadaje_sie": "nadaje się pod podział",
        "sprawdz": "wymaga sprawdzenia",
        "odpusc": "lepiej odpuścić",
    }
    return {"code": code, "label": labels[code], "reason": reason}


def _plan_sentence(in_ouz: bool | None) -> str:
    if in_ouz is True:
        return (
            "Punkt środkowy jest w obszarze uzupełnienia zabudowy. "
            "Nie twierdzę, że działka dostanie warunki zabudowy."
        )
    if in_ouz is False:
        return "Tego wyniku nie traktuję jako odmowy warunków zabudowy."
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

