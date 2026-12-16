"""Uruchomienie z terminala: python -m app.cli 140605_5.0041.26"""

from __future__ import annotations

import json
import sys

from app.analyze import AnalysisError, lookup, summary_from_report
from app.db import upsert_parcel


def main() -> None:
    if len(sys.argv) < 2:
        print("Użycie: python -m app.cli <TERYT albo 'Obręb numer'>", file=sys.stderr)
        raise SystemExit(2)
    query = " ".join(sys.argv[1:])
    try:
        report = lookup(query=query)
    except AnalysisError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1) from exc
    if "candidates" in report:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    wkt = report.pop("wkt")
    upsert_parcel(summary_from_report(report), report, wkt)
    brief = {
        "teryt": report["teryt"],
        "commune": report["commune"],
        "precinct": report["precinct"],
        "area": report["area"],
        "shape": report["shape"],
        "soil": report["soil"],
        "mpzp": report["mpzp"],
        "plan_ogolny": report["plan_ogolny"],
        "road": report["road"],
        "neighbors": report["neighbors"],
        "flood": report["flood"],
        "natura": report["natura"],
        "valuation_ready": report["valuation"]["ready"],
        "median_per_m2": report["valuation"].get("median_per_m2"),
        "value_low": report["valuation"].get("value_low"),
        "value_high": report["valuation"].get("value_high"),
        "geoportal_url": report["geoportal_url"],
    }
    print(json.dumps(brief, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
