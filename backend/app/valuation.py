"""Mediana i widełki z transakcji RCN. To nie jest operat szacunkowy."""

from __future__ import annotations

from datetime import date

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
            "deals": sorted(
                rejected,
                key=lambda item: (
                    item.get("distance_m") is None,
                    item.get("distance_m") if item.get("distance_m") is not None else 10**9,
                ),
            )[:80],
        }
    )
    if summary["ready"] and summary["p25_per_m2"] and summary["p75_per_m2"] and summary["p25_per_m2"] > 0:
        if summary["p75_per_m2"] / summary["p25_per_m2"] >= 4:
            summary["spread_note"] = (
                "Rozrzut stawek jest bardzo duży. Mediana jest wrażliwa na pojedyncze transakcje — "
                "patrz na tabelę, nie tylko na jedną liczbę."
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
        else "Za mało porównywalnych transakcji (potrzeba co najmniej 3), więc nie liczę widełek. Poniżej są transakcje, które usługa faktycznie zwróciła.",
    }
