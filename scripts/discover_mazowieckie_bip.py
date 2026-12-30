#!/usr/bin/env python3
"""Odkrywa i sprawdza adresy BIP gmin oraz starostw województwa mazowieckiego.

Źródła adresów:
- oficjalny eksport podmiotów BIP: https://www.gov.pl/web/bip (plik ZIP),
- istniejące, wcześniej sprawdzone źródła w aplikacji,
- strony jednostek na bip.mazovia.pl,
- typowe wzorce adresów BIP.

Nieudane sprawdzenie zapisuje źródło jako wyłączone, z powodem.
"""

from __future__ import annotations

import argparse
import json
import re
import ssl
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "backend" / "app" / "data" / "mazowieckie_teryt.json"
OUT_PATH = ROOT / "backend" / "app" / "data" / "mazowieckie_bip.json"
EXISTING_SOURCES = ROOT / "backend" / "app" / "tender_sources.py"
BIP_ZIP_URL = "https://aplikacje.gov.pl/app/bip-back/export/subjects/published"
MAZOVIA_LIST = "https://bip.mazovia.pl/jednostki/lista/{letter}"
USER_AGENT = "Ar - Radar gruntow (+https://radargruntow.pl)"
TIMEOUT = 10
WORKERS = 4
HOST_DELAY_S = 0.8

FOLD = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")
SKIP_NAME = (
    "szkola", "przedszkol", "bibliotek", "zlobek", "szpital", "muzeum", "zaklad",
    "przedsiebior", "wodociag", "skarbow", "celn", "policj", "straz", "prokur",
    "komenda", "inspektorat", "nadzor", "urzad pracy", "osrodek pomocy",
    "centrum kultury", "centrum uslug", "dom kultury", "dom pomocy",
)
MAZOVIA_LETTERS = list("ABCDEFGHIJKL") + ["%C5%81", "M", "N", "O", "P", "R", "S", "%C5%9A", "T", "W", "Z", "%C5%BB"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-verify", action="store_true")
    parser.add_argument("--mazovia", action="store_true", help="Dociąga strony jednostek z bip.mazovia.pl.")
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    args = parser.parse_args()
    registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    subjects = _load_bip_subjects()
    mazovia = _load_mazovia_units() if args.mazovia else {}
    existing = _existing_urls()
    units = _build_units(registry, subjects, mazovia, existing)
    if not args.skip_verify:
        _verify_units(units)
    payload = {
        "source": "BIP — eksport podmiotów gov.pl/bip oraz sprawdzenie adresów",
        "bip_export_url": BIP_ZIP_URL,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "units": units,
        "coverage": _coverage(units),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cov = payload["coverage"]
    print(
        f"Zapisano {args.out}: gminy aktywne {cov['gminy_active']}/{cov['gminy_total']}, "
        f"starostwa aktywne {cov['starostwa_active']}/{cov['starostwa_total']}."
    )


def _build_units(registry: dict, subjects: list[dict], mazovia: dict[str, str], existing: dict[str, str]) -> list[dict]:
    by6: dict[str, list[dict]] = {}
    for subject in subjects:
        terc = subject.get("terc") or ""
        if terc.startswith("14") and len(terc) >= 6:
            by6.setdefault(terc[:6], []).append(subject)
    units = []
    for gmina in registry["gminy"]:
        candidates = _gmina_candidates(gmina, by6.get(gmina["teryt"], []), mazovia, existing)
        units.append(
            {
                "kind": "gmina",
                "id": f"gmina-{gmina['teryt']}",
                "teryt": gmina["teryt"],
                "teryt7": gmina["teryt7"],
                "name": gmina["name"],
                "powiat": gmina["powiat"],
                "powiat_teryt": gmina["powiat_teryt"],
                "candidates": candidates,
                "url": candidates[0] if candidates else None,
                "enabled": False,
                "disabled_reason": "Adres BIP nie został jeszcze sprawdzony." if candidates else "Nie znaleziono adresu BIP.",
                "verified_at": None,
                "http_status": None,
            }
        )
    for powiat in registry["powiaty"]:
        if not powiat.get("has_starostwo"):
            continue
        candidates = _starostwo_candidates(powiat, subjects, mazovia, existing)
        units.append(
            {
                "kind": "starostwo",
                "id": f"starostwo-{powiat['teryt']}",
                "teryt": powiat["teryt"],
                "name": powiat["name"],
                "powiat": powiat["name"],
                "powiat_teryt": powiat["teryt"],
                "candidates": candidates,
                "url": candidates[0] if candidates else None,
                "enabled": False,
                "disabled_reason": "Adres BIP nie został jeszcze sprawdzony." if candidates else "Nie znaleziono adresu BIP.",
                "verified_at": None,
                "http_status": None,
            }
        )
    return units


def _gmina_candidates(gmina: dict, subjects: list[dict], mazovia: dict[str, str], existing: dict[str, str]) -> list[str]:
    found: list[str] = []
    existing_url = existing.get(f"gmina:{gmina['teryt']}")
    if existing_url:
        found.append(existing_url)
    offices = [item for item in subjects if _is_gmina_office(item.get("name") or "")]
    if len(offices) > 1:
        offices = _pick_office_for_gmina(gmina, offices)
    for item in offices:
        found.append(item.get("url") or "")
    for item in subjects:
        name = _fold(item.get("name") or "")
        gname = _fold(gmina["name"])
        if name in {f"gmina {gname}", f"miasto {gname}", f"miasto i gmina {gname}"}:
            found.append(item.get("url") or "")
    mazovia_url = mazovia.get(_fold(gmina["name"]))
    if mazovia_url:
        found.append(mazovia_url)
    found.extend(_pattern_urls(gmina["name"], kind="gmina"))
    return _unique_urls(found)


def _starostwo_candidates(powiat: dict, subjects: list[dict], mazovia: dict[str, str], existing: dict[str, str]) -> list[str]:
    found: list[str] = []
    existing_url = existing.get(f"starostwo:{powiat['teryt']}")
    if existing_url:
        found.append(existing_url)
    pname = _fold(powiat["name"])
    for item in subjects:
        name = _fold(item.get("name") or "")
        terc = item.get("terc") or ""
        if "starostwo" not in name:
            continue
        if terc.startswith(powiat["teryt"]) or pname.replace(" ", "") in name.replace(" ", "") or pname in name:
            found.append(item.get("url") or "")
    mazovia_url = mazovia.get(f"starostwo {pname}") or mazovia.get(pname)
    if mazovia_url:
        found.append(mazovia_url)
    found.extend(_pattern_urls(powiat["name"], kind="starostwo"))
    return _unique_urls(found)


def _pick_office_for_gmina(gmina: dict, offices: list[dict]) -> list[dict]:
    gname = _fold(gmina["name"])
    scored = []
    for item in offices:
        name = _fold(item.get("name") or "")
        score = 0
        if gname in name:
            score += 3
        if gmina["type"] == "wiejska" and "gmin" in name and "miast" not in name:
            score += 2
        if gmina["type"] == "miejska" and ("miast" in name or "miejsk" in name):
            score += 2
        if gmina["type"] == "miejsko-wiejska" and ("miasta i gminy" in name or "gminy i miasta" in name or "miejsk" in name):
            score += 2
        scored.append((score, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    best = scored[0][0]
    return [item for score, item in scored if score == best] or offices[:1]


def _pattern_urls(name: str, *, kind: str) -> list[str]:
    slug = _slug(name)
    compact = slug.replace("-", "")
    urls = []
    if kind == "gmina":
        urls.extend(
            [
                f"https://bip.{slug}.pl/",
                f"https://{slug}.bip.gov.pl/",
                f"https://bip.{compact}.pl/",
                f"https://ug{compact}.bip.gov.pl/",
                f"https://bip.ug{compact}.pl/",
            ]
        )
    else:
        urls.extend(
            [
                f"https://bip.powiat-{slug}.pl/",
                f"https://bip.{slug}.pl/",
                f"https://powiat{compact}.bip.gov.pl/",
                f"https://sp{compact}.bip.gov.pl/",
            ]
        )
    return urls


def _verify_units(units: list[dict]) -> None:
    robots: dict[str, RobotFileParser | None] = {}
    last_hit: dict[str, float] = {}

    def check(unit: dict) -> dict:
        reasons = []
        for url in unit.get("candidates") or []:
            result = _probe(url, robots, last_hit)
            if result["ok"]:
                unit["url"] = result["final_url"]
                unit["enabled"] = True
                unit["disabled_reason"] = None
                unit["http_status"] = result["status"]
                unit["verified_at"] = _now()
                unit["platform"] = result.get("platform") or "html"
                return unit
            reasons.append(f"{url}: {result['reason']}")
        unit["enabled"] = False
        unit["url"] = (unit.get("candidates") or [None])[0]
        unit["disabled_reason"] = "; ".join(reasons[:3]) or "Nie znaleziono działającego adresu BIP."
        unit["verified_at"] = _now()
        return unit

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = [pool.submit(check, unit) for unit in units]
        done = 0
        for future in as_completed(futures):
            future.result()
            done += 1
            if done % 25 == 0:
                print(f"Sprawdzono {done}/{len(units)}")


def _probe(url: str, robots: dict, last_hit: dict) -> dict:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return {"ok": False, "reason": "nieprawidłowy adres", "status": None}
    host = f"{parsed.scheme}://{parsed.netloc}"
    _wait_host(host, last_hit)
    allowed, robots_reason = _robots_allowed(url, robots)
    if not allowed:
        return {"ok": False, "reason": robots_reason, "status": None}
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*"})
        context = ssl.create_default_context()
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=context) as response:
            status = getattr(response, "status", 200)
            final_url = response.geturl() or url
            body = response.read(80_000)
            ctype = (response.headers.get("Content-Type") or "").lower()
    except urllib.error.HTTPError as exc:
        return {"ok": False, "reason": f"HTTP {exc.code}", "status": exc.code}
    except Exception as exc:
        # Część BIP ma niepełny łańcuch TLS. Druga próba bez weryfikacji tylko gdy pierwsza padła na SSL.
        if "CERTIFICATE" in str(exc).upper() or "SSL" in str(exc).upper():
            return _probe_insecure(url)
        return {"ok": False, "reason": str(exc)[:180], "status": None}
    return _evaluate_body(status, final_url, body, ctype)


def _probe_insecure(url: str) -> dict:
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*"})
        context = ssl._create_unverified_context()
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=context) as response:
            status = getattr(response, "status", 200)
            final_url = response.geturl() or url
            body = response.read(80_000)
            ctype = (response.headers.get("Content-Type") or "").lower()
    except urllib.error.HTTPError as exc:
        return {"ok": False, "reason": f"HTTP {exc.code}", "status": exc.code}
    except Exception as exc:
        return {"ok": False, "reason": str(exc)[:180], "status": None}
    result = _evaluate_body(status, final_url, body, ctype)
    if result["ok"]:
        result["reason"] = None
    return result


def _evaluate_body(status: int, final_url: str, body: bytes, ctype: str) -> dict:
    if status != 200:
        return {"ok": False, "reason": f"HTTP {status}", "status": status, "final_url": final_url}
    text = body.decode("utf-8", "replace").lower()
    if not text.strip():
        return {"ok": False, "reason": "pusta odpowiedź", "status": status, "final_url": final_url}
    blocked = ("incapsula", "cloudflare", "attention required", "access denied")
    if any(token in text[:1500] for token in blocked) and "bip" not in text[:2000]:
        return {"ok": False, "reason": "strona zablokowała automatyczne pobranie", "status": status, "final_url": final_url}
    looks_html = "html" in ctype or "<html" in text or "<!doctype" in text
    if not looks_html and "xml" not in ctype and "json" not in ctype:
        return {"ok": False, "reason": f"nieobsługiwany typ {ctype or 'nieznany'}", "status": status, "final_url": final_url}
    platform = "spa" if 'id="root"' in text and "/static/js/main." in text else "html"
    return {"ok": True, "reason": None, "status": status, "final_url": final_url, "platform": platform}


def _robots_allowed(url: str, cache: dict) -> tuple[bool, str]:
    parsed = urlparse(url)
    host = f"{parsed.scheme}://{parsed.netloc}"
    if host not in cache:
        parser = RobotFileParser()
        robots_url = host + "/robots.txt"
        try:
            request = urllib.request.Request(robots_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=6) as response:
                text = response.read(50_000).decode("utf-8", "replace")
            parser.parse(text.splitlines())
            cache[host] = parser
        except Exception:
            cache[host] = None
    parser = cache[host]
    if parser is None:
        return True, ""
    if not parser.can_fetch(USER_AGENT, url):
        return False, "wyłączone w robots.txt"
    return True, ""


def _wait_host(host: str, last_hit: dict) -> None:
    now = time.monotonic()
    previous = last_hit.get(host, 0)
    wait = HOST_DELAY_S - (now - previous)
    if wait > 0:
        time.sleep(wait)
    last_hit[host] = time.monotonic()


def _load_bip_subjects() -> list[dict]:
    request = urllib.request.Request(BIP_ZIP_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=40) as response:
        blob = response.read()
    with zipfile.ZipFile(BytesIO(blob)) as archive:
        xml_name = next(name for name in archive.namelist() if name.lower().endswith(".xml"))
        xml_bytes = archive.read(xml_name)
    subjects = []
    for _event, elem in ET.iterparse(BytesIO(xml_bytes), events=("end",)):
        if elem.tag != "row":
            continue
        rec = {}
        for child in elem:
            if list(child):
                rec[child.tag] = {item.tag: (item.text or "").strip() for item in child}
            else:
                rec[child.tag] = (child.text or "").strip()
        terc = ""
        code = rec.get("communeTercCode")
        if isinstance(code, dict):
            terc = code.get("code") or ""
        elif code:
            terc = str(code)
        subjects.append({"name": rec.get("name") or "", "url": rec.get("url") or "", "terc": terc})
        elem.clear()
    return subjects


def _load_mazovia_units() -> dict[str, str]:
    found: dict[str, str] = {}
    for letter in MAZOVIA_LETTERS:
        url = MAZOVIA_LIST.format(letter=letter)
        try:
            html = _get_text(url)
        except Exception:
            continue
        for href, label in _anchors(html):
            if "/jednostki/" not in href or href.endswith("/lista") or "/lista/" in href:
                continue
            page = urljoin(url, href)
            try:
                detail = _get_text(page)
            except Exception:
                continue
            website = _first_external_site(detail)
            if website:
                found[_fold(label)] = website
            time.sleep(0.25)
    return found


def _first_external_site(html: str) -> str | None:
    for href, _label in _anchors(html):
        if not href.startswith("http"):
            continue
        host = urlparse(href).netloc.lower()
        if any(skip in host for skip in ("mazovia.pl", "mazowia.eu", "facebook.", "twitter.", "youtube.", "google.", "typekit.", "migam.")):
            continue
        if "bip" in host or host.endswith(".pl") or host.endswith(".eu"):
            return href
    return None


class _AnchorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.items: list[tuple[str, str]] = []
        self._href = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.items.append((self._href, "".join(self._text).strip()))
            self._href = None
            self._text = []


def _anchors(html: str) -> list[tuple[str, str]]:
    parser = _AnchorParser()
    try:
        parser.feed(html)
    except Exception:
        return re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html or "", flags=re.I | re.S)
    return parser.items


def _get_text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read().decode("utf-8", "replace")


def _existing_urls() -> dict[str, str]:
    text = EXISTING_SOURCES.read_text(encoding="utf-8")
    found: dict[str, str] = {}
    blocks = re.split(r"\n    \{", text)
    for block in blocks:
        url_m = re.search(r'"url":\s*"([^"]+)"', block)
        teryt_m = re.search(r'"teryt_gmina":\s*"([^"]+)"', block)
        powiat_m = re.search(r'"powiat":\s*"([^"]+)"', block)
        gmina_m = re.search(r'"gmina":\s*"([^"]+)"', block)
        if not url_m:
            continue
        url = url_m.group(1)
        if teryt_m:
            found.setdefault(f"gmina:{teryt_m.group(1)[:6]}", url)
        elif powiat_m and (not gmina_m or gmina_m.group(1) in {"None", ""}):
            # filled later via registry names
            found.setdefault(f"powiat-name:{powiat_m.group(1)}", url)
    registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    for powiat in registry["powiaty"]:
        key = f"powiat-name:{powiat['name']}"
        if key in found:
            found[f"starostwo:{powiat['teryt']}"] = found[key]
    return found


def _is_gmina_office(name: str) -> bool:
    folded = _fold(name)
    if any(token in folded for token in SKIP_NAME):
        return False
    if "starostwo" in folded:
        return False
    if "urzad" not in folded:
        return False
    return any(token in folded for token in ("gmin", "miast", "miejsk", "m.st"))


def _coverage(units: list[dict]) -> dict:
    gminy = [item for item in units if item["kind"] == "gmina"]
    starostwa = [item for item in units if item["kind"] == "starostwo"]
    return {
        "gminy_total": len(gminy),
        "gminy_active": sum(1 for item in gminy if item.get("enabled")),
        "gminy_disabled": sum(1 for item in gminy if not item.get("enabled")),
        "starostwa_total": len(starostwa),
        "starostwa_active": sum(1 for item in starostwa if item.get("enabled")),
        "starostwa_disabled": sum(1 for item in starostwa if not item.get("enabled")),
    }


def _unique_urls(urls: list[str]) -> list[str]:
    seen = set()
    out = []
    for raw in urls:
        url = (raw or "").strip()
        if not url:
            continue
        if url.startswith("http://"):
            https = "https://" + url[len("http://") :]
            for candidate in (https, url):
                key = candidate.rstrip("/").lower()
                if key not in seen:
                    seen.add(key)
                    out.append(candidate)
            continue
        key = url.rstrip("/").lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(url)
    return out[:8]


def _slug(name: str) -> str:
    text = _fold(name)
    text = text.replace(" nad ", "-nad-").replace(" ", "-")
    text = re.sub(r"[^a-z0-9\-]+", "", text)
    return re.sub(r"-{2,}", "-", text).strip("-")


def _fold(value: str) -> str:
    return (value or "").lower().translate(FOLD)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


if __name__ == "__main__":
    main()
