"""Mediana i widełki z transakcji RCN. To nie jest operat szacunkowy."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

# Okazja testowa: cena ofertowa za m² jest co najmniej o tyle procent niższa od mediany RCN.
OPPORTUNITY_DISCOUNT_PCT = 30

DISCLAIMER = (
    "To jest orientacja z aktów notarialnych w Rejestrze Cen Nieruchomości, "
    "a nie operat szacunkowy i nie cena, którą na pewno da się uzyskać. "
    "Do mediany wchodzą transakcje z wolnego rynku, dotyczące gruntu niezabudowanego, "
    "z udziałem 1/1 (albo bez podanego udziału), ze stawką od 1 do 2500 zł/m². "
    "Widełki to 25. i 75. percentyl stawki pomnożony przez powierzchnię działki. "
    "RCN nie mówi, czy działka ma warunki zabudowy ani czy leży w obszarze uzupełnienia zabudowy."
)


def quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    frac = pos - lo
    return xs[lo] * (1 - frac) + xs[hi] * frac


def add_months(day: date, months: int) -> date:
    """Odejmij miesiące (months ujemne) bez biblioteki dateutil."""
    month_index = day.year * 12 + (day.month - 1) + months
    year, month0 = divmod(month_index, 12)
    month = month0 + 1
    # Dzień obcinamy do długości miesiąca docelowego.
    month_lengths = [31, 29 if _leap(year) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    day_n = min(day.day, month_lengths[month - 1])
    return date(year, month, day_n)


def _leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def group_transactions(features: list[dict], parcel_geom, radius_m: float) -> list[dict]:
    """Łączy rekordy tej samej transakcji (cena jest ceną całości, nie jednej działki)."""
    groups: dict[str, dict] = {}
    for feature in features:
        tid = feature.get("transaction_id") or feature.get("parcel_id") or ""
        if not tid:
            continue
        geom = feature.get("geom")
        distance = None
        if geom is not None and parcel_geom is not None and not geom.is_empty:
            distance = float(parcel_geom.distance(geom))
        bucket = groups.get(tid)
        if bucket is None:
            bucket = {
                "transaction_id": tid,
                "price": feature.get("price"),
                "document_date": feature.get("document_date"),
                "kind": feature.get("kind") or "",
                "market": feature.get("market") or "",
                "share": feature.get("share") or "",
                "use": feature.get("use") or "",
                "mpzp": feature.get("mpzp") or "",
                "buyer": feature.get("buyer") or "",
                "seller": feature.get("seller") or "",
                "parcel_ids": [],
                "area_m2": feature.get("area_m2"),
                "nier_area_raw": feature.get("nier_area_raw"),
                "distance_m": distance,
                "geom": geom,
            }
            groups[tid] = bucket
        else:
            if feature.get("share") and not bucket["share"]:
                bucket["share"] = feature["share"]
            if bucket["nier_area_raw"] is None and feature.get("nier_area_raw"):
                bucket["nier_area_raw"] = feature["nier_area_raw"]
                bucket["area_m2"] = feature.get("area_m2")
            elif bucket["nier_area_raw"] is None and feature.get("area_m2"):
                bucket["area_m2"] = (bucket["area_m2"] or 0) + feature["area_m2"]
            if distance is not None and (bucket["distance_m"] is None or distance < bucket["distance_m"]):
                bucket["distance_m"] = distance
                if geom is not None:
                    bucket["geom"] = geom
        pid = feature.get("parcel_id")
        if pid and pid not in bucket["parcel_ids"]:
            bucket["parcel_ids"].append(pid)

    deals = []
    for bucket in groups.values():
        if bucket["distance_m"] is None or bucket["distance_m"] > radius_m:
            continue
        area = bucket["area_m2"]
        price = bucket["price"]
        per_m2 = None
        if area and price is not None and area > 0:
            per_m2 = price / area
        deals.append(
            {
                "transaction_id": bucket["transaction_id"],
                "date": bucket["document_date"].isoformat() if bucket["document_date"] else None,
                "price": price,
                "area_m2": None if area is None else round(area, 1),
                "price_per_m2": None if per_m2 is None else round(per_m2, 2),
                "kind": bucket["kind"],
                "market": bucket["market"],
                "share": bucket["share"],
                "use": bucket["use"],
                "mpzp": bucket["mpzp"],
                "distance_m": round(bucket["distance_m"]),
                "parcel_ids": bucket["parcel_ids"],
                "buyer": bucket["buyer"],
                "seller": bucket["seller"],
                "geom": bucket.get("geom"),
            }
        )
    deals.sort(key=lambda item: item["distance_m"])
    return deals


def full_share(share: str) -> bool:
    cleaned = (share or "").replace(" ", "")
    return cleaned in {"", "1/1", "1", "1/1.0"}


def build_valuation(
    deals: list[dict],
    *,
    area_m2: float | None,
    area_source: str,
    today: date,
    months: int = 36,
    radius_m: float = 3000,
) -> dict:
    cutoff = add_months(today, -months)
    comparable = []
    rejected = []
    for deal in deals:
        reason = _reject_reason(deal, cutoff)
        flagged = dict(deal)
        flagged["in_median"] = reason is None
        flagged["reject_reason"] = reason
        if reason is None:
            comparable.append(flagged)
        rejected.append(flagged)

    rates = [item["price_per_m2"] for item in comparable]
    similar = []
    if area_m2:
        low_band = area_m2 * 0.3
        high_band = area_m2 * 3
        similar = [
            item for item in comparable
            if item["area_m2"] is not None and low_band <= item["area_m2"] <= high_band
        ]
    use_set = similar if len(similar) >= 3 else comparable
    basis = "podobny metraż (od 0,3 do 3 razy powierzchnia działki)" if use_set is similar and similar else "wszystkie grunty niezabudowane w promieniu"
    summary = _range_from(use_set, area_m2)
    summary.update(_inner_band(use_set, area_m2))
    used = {id(item) for item in use_set} if summary["ready"] else set()
    for item in rejected:
        item["in_median"] = id(item) in used
        if item["reject_reason"] is None and not item["in_median"] and summary["ready"] and use_set is similar:
            item["reject_reason"] = "inna powierzchnia niż porównywana działka"
    summary.update(
        {
            "radius_m": radius_m,
            "months": months,
            "cutoff": cutoff.isoformat(),
            "comparable_count": len(comparable),
            "similar_area_count": len(similar),
            "basis": basis if summary["ready"] else basis,
            "area_m2_used": None if area_m2 is None else round(area_m2, 1),
            "area_source": area_source,
            "disclaimer": DISCLAIMER,
            "deals": [
                {k: v for k, v in item.items() if k != "geom"}
                for item in sorted(
                    rejected,
                    key=lambda item: (
                        item.get("distance_m") is None,
                        item.get("distance_m") if item.get("distance_m") is not None else 10**9,
                    ),
                )[:80]
            ],
        }
    )
    if summary["ready"] and summary["p25_per_m2"] and summary["p75_per_m2"] and summary["p25_per_m2"] > 0:
        if summary["p75_per_m2"] / summary["p25_per_m2"] >= 4:
            summary["spread_note"] = (
                "Rozrzut stawek jest bardzo duży. Mediana jest wrażliwa na pojedyncze transakcje — "
                "warto zestawić ją z najbliższymi sprzedażami, nie tylko z jedną liczbą."
            )
    return summary


def _reject_reason(deal: dict, cutoff: date) -> str | None:
    if not deal.get("date"):
        return "brak daty aktu"
    deal_day = date.fromisoformat(deal["date"])
    if deal_day < cutoff:
        return "starsza niż okno czasowe"
    if deal.get("market") and deal["market"] != "wolnyRynek":
        return "to nie jest wolny rynek"
    if deal.get("kind") and deal["kind"] != "nieruchomoscGruntowaNiezabudowana":
        return "nieruchomość zabudowana albo inny rodzaj"
    if not full_share(deal.get("share") or ""):
        return "udział inny niż 1/1"
    rate = deal.get("price_per_m2")
    if rate is None:
        return "brak powierzchni do przeliczenia stawki"
    if rate < 1 or rate > 2500:
        return "stawka poza przedziałem 1–2500 zł/m²"
    return None


def meets_discount_threshold(discount_pct: float | None, threshold_pct: float) -> bool:
    """Ten sam próg co na karcie: procent zaokrąglony do 0,01 i porównany z progiem abonenta."""
    if discount_pct is None:
        return False
    shown = Decimal(str(discount_pct)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    threshold = Decimal(str(threshold_pct)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return shown >= threshold


def asking_context(report: dict) -> dict:
    """Powierzchnia i mediana, których wolno użyć do porównania z ceną ofertową."""
    valuation = report.get("valuation") or {}
    area = valuation.get("area_m2_used")
    if area is None:
        area = (report.get("area") or {}).get("ewid_m2")
    if area is None:
        area = report.get("filter_area_m2")
    ready = bool(valuation.get("ready"))
    median = valuation.get("median_per_m2") if ready else None
    return {
        "valuation_ready": ready,
        "area_m2": None if area is None else float(area),
        "median_per_m2": None if median is None else float(median),
    }


def compare_asking_price(
    asking_price_pln: float,
    *,
    area_m2: float | None,
    median_per_m2: float | None,
    valuation_ready: bool,
    threshold_pct: float = OPPORTUNITY_DISCOUNT_PCT,
) -> dict:
    """Rabat ceny ofertowej względem mediany RCN.

    Porównanie powstaje tylko wtedy, gdy widełki są gotowe (co najmniej
    3 porównywalne transakcje) i da się policzyć stawkę za m².
    Dodatni rabat oznacza cenę niższą od mediany. Próg i liczby na karcie
    korzystają z procentu zaokrąglonego do 0,01 punktu, żeby werdykt
    zgadzał się z tym, co widać.
    """

    def money(value: Decimal) -> float:
        return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    asking = Decimal(str(asking_price_pln))
    threshold = Decimal(str(threshold_pct)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    area = None if area_m2 is None else Decimal(str(area_m2))
    asking_per_m2 = None
    if area is not None and area > 0 and asking > 0:
        asking_per_m2 = money(asking / area)

    result = {
        "asking_price_pln": money(asking) if asking > 0 else float(asking),
        "area_m2": None if area is None else float(area.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)),
        "asking_per_m2": asking_per_m2,
        "rcn_median_per_m2": None,
        "discount_pct": None,
        "threshold_pct": float(threshold),
        "meets_threshold": None,
        "comparable": False,
        "disclaimer": DISCLAIMER,
        "reason": None,
    }
    if asking <= 0 or result["asking_price_pln"] <= 0:
        result["asking_price_pln"] = float(asking) if asking > 0 else 0.0
        result["asking_per_m2"] = None
        result["reason"] = "Podaj cenę ofertową większą od zera."
        return result
    if not valuation_ready:
        result["reason"] = (
            "Porównanie z medianą RCN jest możliwe dopiero wtedy, gdy są co najmniej "
            "3 porównywalne transakcje. Bez tego rabat nie jest liczony."
        )
        return result
    if median_per_m2 is None or Decimal(str(median_per_m2)) <= 0:
        result["reason"] = "Brak mediany RCN, więc rabat nie jest liczony."
        return result
    if asking_per_m2 is None:
        result["reason"] = "Brak powierzchni działki, więc cena za m² ani rabat nie są liczone."
        return result

    median = Decimal(str(median_per_m2))
    per_m2 = asking / area
    discount = ((median - per_m2) / median) * Decimal(100)
    shown = discount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    result["rcn_median_per_m2"] = money(median)
    result["discount_pct"] = float(shown)
    result["meets_threshold"] = shown >= threshold
    result["comparable"] = True
    return result


MIN_ZONE_COMPS = 5
_ZONE_FALLBACKS = (
    ("strefa 0,3–3×", "zone", 0.3, 3.0),
    ("strefa 0,2–5×", "zone", 0.2, 5.0),
    ("powierzchnia całej działki 0,3–3×", "parcel", 0.3, 3.0),
    ("bez filtra powierzchni", "none", None, None),
)


def built_up_or_urban(deal: dict) -> bool:
    """Grunt zabudowany albo zurbanizowany nie jest porównaniem dla działki niezabudowanej."""
    kind = (deal.get("kind") or "").lower()
    use = (deal.get("use") or "").lower()
    if kind and kind != "nieruchomoscgruntowaniezabudowana":
        return True
    return any(token in use for token in ("zabudow", "zurbaniz", "budyn"))


def zone_valuation(
    deals: list[dict],
    *,
    area_m2: float | None,
    today: date,
    months: int = 36,
    parcel_area_m2: float | None = None,
) -> dict:
    """Mediana strefy z filtrów powierzchni i bez gruntów zabudowanych. Bez 5 stawek nie ma mediany."""
    cutoff = add_months(today, -months)
    comparable = []
    for deal in deals:
        if _reject_reason(deal, cutoff) is None and deal.get("price_per_m2") is not None and not built_up_or_urban(deal):
            comparable.append(deal)
    comparable.sort(key=lambda item: (item.get("distance_m") is None, item.get("distance_m") or 10**9))

    chosen: list[dict] = []
    fallback = None
    for label, kind, low, high in _ZONE_FALLBACKS:
        if kind == "zone":
            ref = area_m2
        elif kind == "parcel":
            ref = parcel_area_m2
        else:
            ref = None
        if kind != "none" and not ref:
            continue
        if kind == "none":
            subset = list(comparable)
        else:
            subset = [
                item
                for item in comparable
                if item.get("area_m2") is not None and ref * low <= item["area_m2"] <= ref * high
            ]
        if len(subset) >= MIN_ZONE_COMPS:
            chosen = subset
            fallback = label
            break
    summary = _range_from(chosen, area_m2)
    summary.update(_inner_band(chosen, area_m2))
    summary["n"] = len(chosen)
    summary["fallback"] = fallback
    summary["ready"] = len(chosen) >= MIN_ZONE_COMPS and summary.get("median_per_m2") is not None
    summary["comps"] = [
        {k: v for k, v in item.items() if k != "geom"}
        for item in chosen[:12]
    ]
    if not summary["ready"]:
        summary["median_per_m2"] = None
        summary["p25_per_m2"] = None
        summary["p75_per_m2"] = None
        summary["value_low"] = None
        summary["value_median"] = None
        summary["value_high"] = None
        summary["empty_note"] = (
            "Za mało porównywalnych transakcji w tej strefie (potrzeba co najmniej 5), "
            "więc mediana nie jest podawana. Stawka nie jest wymyślana."
        )
    return summary


def zone_weighted_estimate(zoning: dict, zone_rcn: dict) -> dict | None:
    """Wartość działki jako suma stref: P25, mediana i P75 każdej strefy razy jej powierzchnia."""
    parts = []
    for key, area_key in (("building", "building_m2"), ("agricultural", "agricultural_m2")):
        zone = zone_rcn.get(key) or {}
        area = zoning.get(area_key)
        if not zone.get("ready") or area is None:
            return None
        if zone.get("p25_per_m2") is None or zone.get("median_per_m2") is None or zone.get("p75_per_m2") is None:
            return None
        parts.append(
            {
                "key": key,
                "area_m2": float(area),
                "p25_per_m2": float(zone["p25_per_m2"]),
                "median_per_m2": float(zone["median_per_m2"]),
                "p75_per_m2": float(zone["p75_per_m2"]),
                "p40_per_m2": None if zone.get("p40_per_m2") is None else float(zone["p40_per_m2"]),
                "p60_per_m2": None if zone.get("p60_per_m2") is None else float(zone["p60_per_m2"]),
                "n": zone.get("n"),
                "fallback": zone.get("fallback"),
            }
        )
    if not parts:
        return None
    low = round(sum(item["p25_per_m2"] * item["area_m2"] for item in parts))
    mid = round(sum(item["median_per_m2"] * item["area_m2"] for item in parts))
    high = round(sum(item["p75_per_m2"] * item["area_m2"] for item in parts))
    if mid < low:
        low = mid
    if mid > high:
        high = mid
    p40 = None
    p60 = None
    if all(item["p40_per_m2"] is not None and item["p60_per_m2"] is not None for item in parts):
        p40 = round(sum(item["p40_per_m2"] * item["area_m2"] for item in parts))
        p60 = round(sum(item["p60_per_m2"] * item["area_m2"] for item in parts))
    return {
        "value_low": low,
        "value_median": mid,
        "value_high": high,
        "value_p40": p40,
        "value_p60": p60,
        "p25_per_m2": None,
        "p75_per_m2": None,
        "parts": parts,
        "road_m2": zoning.get("road_m2"),
    }


def customer_headline(valuation: dict, zone_estimate: dict | None) -> dict | None:
    """Nagłówek dla klienta: przy dwóch metodach widełki między nimi, nie P25–P75."""
    whole = valuation.get("value_median") if valuation.get("ready") else None
    zone = None if not zone_estimate else zone_estimate.get("value_median")
    if whole is not None and zone is not None:
        conservative = round(float(whole))
        optimistic = round(float(zone))
        low, high = sorted((conservative, optimistic))
        return {
            "mode": "two_methods",
            "conservative": conservative,
            "optimistic": optimistic,
            "value_low": low,
            "value_high": high,
            "low_tys": int(round(low / 1000)),
            "high_tys": int(round(high / 1000)),
            "sparse": False,
            "note": _two_method_note(valuation, whole, zone),
        }
    source = zone_estimate if zone is not None else valuation if whole is not None else None
    if not source or source.get("value_median") is None:
        return None
    low_v = source.get("value_low")
    high_v = source.get("value_high")
    sparse = bool(low_v and high_v and float(low_v) > 0 and float(high_v) / float(low_v) > 2.5)
    if sparse and source.get("value_p40") is not None and source.get("value_p60") is not None:
        low, high = source["value_p40"], source["value_p60"]
    else:
        low, high = source.get("value_low"), source.get("value_high")
    mid = round(float(source["value_median"]))
    if low is not None and mid < low:
        low = mid
    if high is not None and mid > high:
        high = mid
    return {
        "mode": "single",
        "value_median": mid,
        "value_low": None if low is None else round(float(low)),
        "value_high": None if high is None else round(float(high)),
        "sparse": sparse,
        "note": (
            "Dane są rzadkie: rozrzut stawek jest duży, więc widełki zawężono do środkowych transakcji."
            if sparse
            else None
        ),
    }


def _two_method_note(valuation: dict, whole: float, zone: float) -> str:
    rate = valuation.get("median_per_m2")
    rate_bit = ""
    if rate is not None:
        rate_bit = " (" + f"{float(rate):.2f}".replace(".", ",") + " zł/m²)"
    basis = valuation.get("basis") or "ogólnej mediany cen gruntu w okolicy"
    whole_desc = (
        "wycena całej działki według ogólnej mediany cen gruntu w okolicy"
        f"{rate_bit}, która łączy transakcje rolne i budowlane"
    )
    if "podobny metraż" in basis:
        whole_desc += ", z działek o podobnej powierzchni"
    zone_desc = (
        "wycena, w której część budowlana sprzedaje się po cenach gruntu budowlanego, "
        "a reszta po cenach gruntu rolnego, zgodnie z planem"
    )
    if float(whole) <= float(zone):
        return f"Niższa kwota to {whole_desc}. Wyższa to {zone_desc}."
    return f"Niższa kwota to {zone_desc}. Wyższa to {whole_desc}."


def _inner_band(deals: list[dict], area_m2: float | None) -> dict:
    rates = [item["price_per_m2"] for item in deals if item.get("price_per_m2") is not None]
    p40 = quantile(rates, 0.40)
    p60 = quantile(rates, 0.60)
    ready = len(rates) >= 3 and area_m2 is not None
    return {
        "p40_per_m2": None if p40 is None else round(p40, 2),
        "p60_per_m2": None if p60 is None else round(p60, 2),
        "value_p40": None if not ready or p40 is None else round(p40 * area_m2),
        "value_p60": None if not ready or p60 is None else round(p60 * area_m2),
    }


def _range_from(deals: list[dict], area_m2: float | None) -> dict:
    rates = [item["price_per_m2"] for item in deals]
    median = quantile(rates, 0.5)
    p25 = quantile(rates, 0.25)
    p75 = quantile(rates, 0.75)
    ready = len(rates) >= 3 and area_m2 is not None and median is not None
    return {
        "ready": ready,
        "n": len(rates),
        "median_per_m2": None if median is None else round(median, 2),
        "p25_per_m2": None if p25 is None else round(p25, 2),
        "p75_per_m2": None if p75 is None else round(p75, 2),
        "value_low": None if not ready or p25 is None else round(p25 * area_m2),
        "value_median": None if not ready else round(median * area_m2),
        "value_high": None if not ready or p75 is None else round(p75 * area_m2),
        "empty_note": None
        if ready
        else "Za mało porównywalnych transakcji (potrzeba co najmniej 3), więc widełki nie są liczone. Poniżej są transakcje, które usługa faktycznie zwróciła.",
    }
