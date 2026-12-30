#!/usr/bin/env python3
"""Buduje rejestr powiatów i gmin województwa mazowieckiego z pliku TERC GUS.

Źródło: https://eteryt.stat.gov.pl/ — plik pełny TERC, wersja urzędowa (CSV).
Wynik: backend/app/data/mazowieckie_teryt.json
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_PATH = ROOT / "backend" / "app" / "data" / "mazowieckie_teryt.json"
TERC_PAGE = (
    "https://eteryt.stat.gov.pl/eTeryt/rejestr_teryt/udostepnianie_danych/"
    "baza_teryt/uzytkownicy_indywidualni/pobieranie/pliki_pelne.aspx"
)
USER_AGENT = "Ar - Radar gruntow (+https://radargruntow.pl; TERYT registry)"
WOJ = "14"

TYPE_BY_RODZ = {
    "1": "miejska",
    "2": "wiejska",
    "3": "miejsko-wiejska",
}

POWIAT_TYPE = {
    "powiat": "powiat",
    "miasto na prawach powiatu": "miasto na prawach powiatu",
    "miasto stołeczne, na prawach powiatu": "miasto na prawach powiatu",
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, help="Lokalny plik TERC CSV zamiast pobierania z GUS.")
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    args = parser.parse_args()
    csv_text, file_stamp, source_file = _load_csv(args.csv)
    payload = build_registry(csv_text, stan_na=None, source_file=source_file)
    if not payload.get("stan_na"):
        payload["stan_na"] = file_stamp or ""
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"Zapisano {args.out}: {len(payload['powiaty'])} powiatów, "
        f"{len(payload['gminy'])} gmin, stan na {payload['stan_na']}."
    )


def build_registry(csv_text: str, *, stan_na: str | None, source_file: str) -> dict:
    rows = list(csv.DictReader(io.StringIO(csv_text), delimiter=";"))
    maz = [row for row in rows if (row.get("WOJ") or "").strip() == WOJ]
    if not maz:
        raise SystemExit("W pliku TERC nie ma wierszy województwa 14.")
    woj_row = next((row for row in maz if not row.get("POW") and not row.get("GMI")), None)
    powiaty = []
    gminy = []
    powiat_names: dict[str, str] = {}
    for row in maz:
        pow_code = (row.get("POW") or "").strip()
        gmi = (row.get("GMI") or "").strip()
        rodz = (row.get("RODZ") or "").strip()
        name = (row.get("NAZWA") or "").strip()
        extra = (row.get("NAZWA_DOD") or "").strip()
        stamp = (row.get("STAN_NA") or "").strip()
        if stamp and not stan_na:
            stan_na = stamp
        if pow_code and not gmi:
            teryt = f"{WOJ}{pow_code}"
            powiat_names[teryt] = name
            powiaty.append(
                {
                    "teryt": teryt,
                    "name": name,
                    "type": POWIAT_TYPE.get(extra, extra or "powiat"),
                    "name_extra": extra,
                    "has_starostwo": extra == "powiat",
                }
            )
            continue
        if pow_code and gmi and rodz in TYPE_BY_RODZ:
            teryt6 = f"{WOJ}{pow_code}{gmi}"
            powiat_teryt = f"{WOJ}{pow_code}"
            gminy.append(
                {
                    "teryt": teryt6,
                    "teryt7": f"{teryt6}{rodz}",
                    "name": name,
                    "type": TYPE_BY_RODZ[rodz],
                    "rodz": rodz,
                    "name_extra": extra,
                    "powiat_teryt": powiat_teryt,
                    "powiat": powiat_names.get(powiat_teryt) or "",
                }
            )
    for gmina in gminy:
        if not gmina["powiat"]:
            gmina["powiat"] = powiat_names.get(gmina["powiat_teryt"], "")
    powiaty.sort(key=lambda item: item["teryt"])
    gminy.sort(key=lambda item: item["teryt"])
    if len(powiaty) != 42:
        raise SystemExit(f"Oczekiwano 42 powiatów, jest {len(powiaty)}.")
    if len(gminy) < 300:
        raise SystemExit(f"Za mało gmin w rejestrze: {len(gminy)}.")
    return {
        "source": "GUS TERYT — rejestr TERC, wersja urzędowa",
        "source_url": TERC_PAGE,
        "source_file": source_file,
        "stan_na": stan_na or "",
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "wojewodztwo": {
            "teryt": WOJ,
            "name": (woj_row or {}).get("NAZWA", "MAZOWIECKIE").strip().lower(),
            "name_extra": (woj_row or {}).get("NAZWA_DOD", "województwo"),
        },
        "powiaty": powiaty,
        "gminy": gminy,
    }


def _load_csv(local: Path | None) -> tuple[str, str | None, str]:
    if local:
        text = local.read_text(encoding="utf-8-sig")
        return text, _stan_from_name(local.name), local.name
    blob, filename = _download_terc_zip()
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        csv_name = next(name for name in archive.namelist() if name.lower().endswith(".csv"))
        text = archive.read(csv_name).decode("utf-8-sig")
    return text, _stan_from_name(filename or csv_name), csv_name


def _download_terc_zip() -> tuple[bytes, str]:
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    opener.addheaders = [("User-Agent", USER_AGENT)]
    html = opener.open(TERC_PAGE, timeout=40).read().decode("utf-8", "replace")
    viewstate = _hidden(html, "__VIEWSTATE")
    generator = _hidden(html, "__VIEWSTATEGENERATOR")
    payload = {
        "__EVENTTARGET": "ctl00$body$BTERCUrzedowyPobierz",
        "__EVENTARGUMENT": "",
        "__VIEWSTATE": viewstate,
        "__VIEWSTATEGENERATOR": generator,
    }
    validation = _hidden(html, "__EVENTVALIDATION", required=False)
    if validation:
        payload["__EVENTVALIDATION"] = validation
    request = urllib.request.Request(
        TERC_PAGE,
        data=urllib.parse.urlencode(payload).encode(),
        method="POST",
    )
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    request.add_header("Referer", TERC_PAGE)
    request.add_header("User-Agent", USER_AGENT)
    with opener.open(request, timeout=60) as response:
        blob = response.read()
        disp = response.headers.get("Content-Disposition") or ""
    if not blob.startswith(b"PK"):
        raise SystemExit("GUS nie oddał archiwum ZIP z plikiem TERC.")
    match = re.search(r"filename=([^;]+)", disp)
    filename = (match.group(1).strip(" \"'") if match else "TERC_Urzedowy.zip")
    return blob, filename


def _hidden(html: str, field_id: str, *, required: bool = True) -> str:
    match = re.search(rf'id="{re.escape(field_id)}" value="([^"]*)"', html)
    if not match:
        if required:
            raise SystemExit(f"Na stronie GUS brak pola {field_id}.")
        return ""
    return match.group(1)


def _stan_from_name(name: str) -> str | None:
    match = re.search(r"(20\d{2}-\d{2}-\d{2})", name or "")
    return match.group(1) if match else None


if __name__ == "__main__":
    main()
