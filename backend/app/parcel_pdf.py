"""Raport PDF działki z zapisanego prześwietlenia (karta, RCN, planowanie)."""

from __future__ import annotations

import io
from datetime import datetime, timezone
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

_FONT_CANDIDATES = (
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
)
_FONT_BOLD_CANDIDATES = (
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
)
_FONT = "Helvetica"
_FONT_BOLD = "Helvetica-Bold"
_FONTS_READY = False


def build_parcel_pdf(report: dict) -> bytes:
    """Składa raport A4 z pól karty działki. Brakujące wartości zostają jako „brak danych”."""
    _ensure_fonts()
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 18 * mm
    pdf.setTitle(f"Raport działki {report.get('teryt') or ''}".strip())
    pdf.setAuthor("Ar — Radar gruntów")

    def line(text: str, *, bold: bool = False, size: int = 10, gap: float = 5.2 * mm) -> None:
        nonlocal y
        if y < 18 * mm:
            pdf.showPage()
            y = height - 18 * mm
            pdf.setFillColorRGB(0.05, 0.09, 0.12)
        pdf.setFont(_FONT_BOLD if bold else _FONT, size)
        pdf.drawString(18 * mm, y, _clip(text, 108 if size <= 10 else 90))
        y -= gap

    pdf.setFillColorRGB(0.05, 0.36, 0.36)
    pdf.setFont(_FONT_BOLD, 16)
    pdf.drawString(18 * mm, y, "Ar — Radar gruntów")
    y -= 8 * mm
    pdf.setFillColorRGB(0.05, 0.09, 0.12)
    line("Raport PDF działki", bold=True, size=13, gap=7 * mm)
    line(f"TERYT: {report.get('teryt') or 'brak danych'}", bold=True)
    place = ", ".join(
        part for part in (report.get("commune"), report.get("county"), report.get("voivodeship")) if part
    )
    line(f"Lokalizacja: {place or 'brak danych'}")
    line(
        f"Obręb {report.get('precinct') or 'brak danych'}, działka {report.get('parcel_number') or 'brak danych'}"
    )
    analyzed = report.get("analyzed_at") or datetime.now(timezone.utc).isoformat()
    line(f"Data analizy: {analyzed}")
    y -= 2 * mm

    area = report.get("area") or {}
    shape = report.get("shape") or {}
    line("Powierzchnia i kształt", bold=True, size=12, gap=6 * mm)
    line(f"Powierzchnia ewidencyjna: {_m2(area.get('ewid_m2'))}")
    line(f"Powierzchnia z geometrii: {_m2(area.get('geom_m2'))}")
    line(f"Zwartość: {shape.get('compactness') if shape.get('compactness') is not None else 'brak danych'}")
    line(f"Węższy bok: {shape.get('min_width_m') if shape.get('min_width_m') is not None else 'brak danych'} m")

    soil = report.get("soil") or {}
    line("Gleba", bold=True, size=12, gap=6 * mm)
    line(f"Kontur: {soil.get('raw') or 'brak danych'}")
    line(f"Klasy: {', '.join(soil.get('classes') or []) or 'brak danych'}")
    line(f"Klasy I–III: {_yes_no(soil.get('has_protected_soil_1_3'))}")

    mpzp = report.get("mpzp") or {}
    plan = report.get("plan_ogolny") or {}
    zoning = report.get("zoning") or {}
    line("Planowanie", bold=True, size=12, gap=6 * mm)
    line(f"MPZP: {_yes_no(mpzp.get('has_mpzp'))}")
    line(f"Plan ogólny / OUZ: {_ouz(plan)}")
    line(f"Strefy: {zoning.get('summary') or zoning.get('note') or 'brak danych'}")

    road = report.get("road") or {}
    neighbors = report.get("neighbors") or {}
    line("Droga i sąsiedztwo", bold=True, size=12, gap=6 * mm)
    line(f"Styk z drogą publiczną: {_yes_no(road.get('direct_public_road_access'))}")
    line(f"Budynki w 100 m: {neighbors.get('count') if neighbors.get('count') is not None else 'brak danych'}")

    flood = report.get("flood") or {}
    natura = report.get("natura") or {}
    kowr = report.get("kowr") or {}
    line("Powódź, przyroda, KOWR", bold=True, size=12, gap=6 * mm)
    line(f"Strefa powodzi: {_yes_no(flood.get('value'))}")
    line(f"Natura 2000: {_yes_no(natura.get('value'))}")
    line(f"Zasób KOWR: {_yes_no(kowr.get('value'))}")

    valuation = report.get("valuation") or {}
    line("Rejestr Cen Nieruchomości", bold=True, size=12, gap=6 * mm)
    if valuation.get("ready"):
        line(f"Mediana: {_money(valuation.get('median_per_m2'))} zł/m²")
        line(
            f"Widełki: {_money(valuation.get('value_low'))} – {_money(valuation.get('value_high'))} zł"
        )
        line(f"Liczba transakcji: {valuation.get('n') if valuation.get('n') is not None else 'brak danych'}")
    else:
        line("Widełki RCN: brak danych (za mało porównywalnych transakcji)")
    line(valuation.get("disclaimer") or "Orientacja z RCN, nie operat szacunkowy.")

    verdict = report.get("verdict") or {}
    line("Werdykt", bold=True, size=12, gap=6 * mm)
    line(verdict.get("label") or verdict.get("summary") or "brak danych")
    if verdict.get("detail"):
        line(str(verdict.get("detail")))

    y -= 3 * mm
    line("Dane mają charakter poglądowy i nie zastępują dokumentów źródłowych.", size=9)
    line("https://radargruntow.pl", size=9)
    pdf.save()
    return buffer.getvalue()


def _ensure_fonts() -> None:
    global _FONT, _FONT_BOLD, _FONTS_READY
    if _FONTS_READY:
        return
    regular = next((path for path in _FONT_CANDIDATES if path.exists()), None)
    bold = next((path for path in _FONT_BOLD_CANDIDATES if path.exists()), None)
    if regular:
        pdfmetrics.registerFont(TTFont("ArSans", str(regular)))
        _FONT = "ArSans"
    if bold:
        pdfmetrics.registerFont(TTFont("ArSans-Bold", str(bold)))
        _FONT_BOLD = "ArSans-Bold"
    elif regular:
        _FONT_BOLD = _FONT
    _FONTS_READY = True


def _clip(text: str, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _m2(value) -> str:
    if value is None:
        return "brak danych"
    try:
        return f"{int(round(float(value)))} m²"
    except (TypeError, ValueError):
        return "brak danych"


def _money(value) -> str:
    if value is None:
        return "brak"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "brak"
    if abs(number - round(number)) < 0.001:
        return str(int(round(number)))
    return f"{number:.2f}".replace(".", ",")


def _yes_no(value) -> str:
    if value is True:
        return "tak"
    if value is False:
        return "nie"
    return "brak danych"


def _ouz(plan: dict) -> str:
    if plan.get("in_ouz") is True:
        return "w obszarze uzupełnienia zabudowy"
    if plan.get("in_ouz") is False:
        return "poza OUZ albo brak potwierdzenia"
    return plan.get("note") or "brak danych"
