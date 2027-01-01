"""Raport PDF działki z zapisanego prześwietlenia (karta, RCN, planowanie)."""

from __future__ import annotations

import io
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.enums import TA_JUSTIFY, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image,
    KeepTogether,
    PageTemplate,
    Paragraph,
    Table,
    TableStyle,
)

import re

from app.config import (
    RCN_MONTHS,
    RCN_RADIUS_M,
    GDOS_WFS,
    ISOK_WMS,
    KIEG_WMS,
    KIMPZP_WMS,
    KIUT_WMS,
    KOWR_WMS,
    PLAN_OGOLNY_WMS,
    RCN_WFS,
    ULDK_URL,
    public_base_url,
)
from app.flip import refresh_verdict_wording
from app.parcel_map import render_parcel_map_with_meta
from app.valuation import DISCLAIMER

_FONT_DIR = Path(__file__).resolve().parent / "fonts"
_BUNDLED_REGULAR = _FONT_DIR / "DejaVuSans.ttf"
_BUNDLED_BOLD = _FONT_DIR / "DejaVuSans-Bold.ttf"
_FONT_CANDIDATES = (
    _BUNDLED_REGULAR,
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
)
_FONT_BOLD_CANDIDATES = (
    _BUNDLED_BOLD,
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
)
_FONT = "Helvetica"
_FONT_BOLD = "Helvetica-Bold"
_FONTS_READY = False
_WARSAW = ZoneInfo("Europe/Warsaw")
_NBSP = "\u00a0"
_MONTHS = (
    "stycznia",
    "lutego",
    "marca",
    "kwietnia",
    "maja",
    "czerwca",
    "lipca",
    "sierpnia",
    "września",
    "października",
    "listopada",
    "grudnia",
)
_POLISH_GLYPHS = "ąęśćźżłóńĄĘŚĆŹŻŁÓŃ"
_BRAND = colors.Color(0.05, 0.36, 0.36)
_INK = colors.Color(0.08, 0.12, 0.16)
_MUTED = colors.Color(0.32, 0.38, 0.42)
_RULE = colors.Color(0.78, 0.82, 0.82)
_HEAD_BG = colors.Color(0.93, 0.96, 0.95)
_SOURCE_LINKS = {
    "uldk": ULDK_URL,
    "kieg": KIEG_WMS,
    "mpzp": KIMPZP_WMS,
    "plan_ogolny": PLAN_OGOLNY_WMS,
    "kiut": KIUT_WMS,
    "kowr": KOWR_WMS,
    "flood": ISOK_WMS,
    "natura": GDOS_WFS,
    "osm": "https://www.openstreetmap.org/",
    "rcn": RCN_WFS,
    "zoning": "https://integracja.gugik.gov.pl/eziudp/",
}


def registered_pdf_fonts() -> tuple[str, str]:
    """Nazwy czcionek używanych w raporcie. Helvetica oznacza brak fontu z polskimi znakami."""
    _ensure_fonts()
    return _FONT, _FONT_BOLD


def font_covers_polish(font_name: str | None = None) -> bool:
    _ensure_fonts()
    name = font_name or _FONT
    if name in {"Helvetica", "Helvetica-Bold", "Times-Roman", "Courier"}:
        return False
    try:
        face = pdfmetrics.getFont(name).face
    except Exception:
        return False
    mapping = getattr(face, "charToGlyph", None) or {}
    return all(mapping.get(ord(char)) for char in _POLISH_GLYPHS)


def build_parcel_pdf(report: dict) -> bytes:
    """Składa raport A4 z pól karty działki. Brakujące wartości zostają jako „brak danych”."""
    _ensure_fonts()
    if _FONT in {"Helvetica", "Helvetica-Bold"} or not font_covers_polish(_FONT):
        raise RuntimeError("Brak czcionki z polskimi znakami do raportu PDF.")
    report = dict(report or {})
    surroundings = report.get("surroundings")
    if isinstance(surroundings, dict):
        from app.surroundings import _incomplete_surroundings, refresh_surroundings

        if surroundings.get("partial") or _incomplete_surroundings(surroundings):
            report = refresh_surroundings(report)
    asking = _asking_comparison(report)
    if asking and not report.get("asking"):
        report["asking"] = asking

    buffer = io.BytesIO()
    teryt = report.get("teryt") or ""
    generated = datetime.now(_WARSAW)
    doc = BaseDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=20 * mm,
        bottomMargin=18 * mm,
        title=f"Raport działki {teryt}".strip(),
        author="Radar Gruntów",
    )
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="normal")
    doc.addPageTemplates(
        [
            PageTemplate(
                id="report",
                frames=[frame],
                onPage=lambda canvas, document: _draw_page(canvas, document, report, generated),
            )
        ]
    )
    styles = _styles()
    story = _story(report, styles, generated)
    doc.build(story)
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
    if regular:
        pdfmetrics.registerFontFamily(
            "ArSans",
            normal=_FONT,
            bold=_FONT_BOLD,
            italic=_FONT,
            boldItalic=_FONT_BOLD,
        )
    _FONTS_READY = True


def _styles() -> dict[str, ParagraphStyle]:
    return {
        "kicker": ParagraphStyle(
            "kicker",
            fontName=_FONT,
            fontSize=8.5,
            leading=11,
            textColor=_BRAND,
            tracking=0.4,
        ),
        "h1": ParagraphStyle(
            "h1",
            fontName=_FONT_BOLD,
            fontSize=16,
            leading=20,
            textColor=_INK,
            spaceAfter=2 * mm,
        ),
        "h2": ParagraphStyle(
            "h2",
            fontName=_FONT_BOLD,
            fontSize=12,
            leading=15,
            textColor=_BRAND,
            spaceBefore=2.2 * mm,
            spaceAfter=1.2 * mm,
            keepWithNext=True,
        ),
        "body": ParagraphStyle(
            "body",
            fontName=_FONT,
            fontSize=9.5,
            leading=13,
            textColor=_INK,
            alignment=TA_LEFT,
            spaceAfter=1.4 * mm,
        ),
        "small": ParagraphStyle(
            "small",
            fontName=_FONT,
            fontSize=8.2,
            leading=11,
            textColor=_MUTED,
            alignment=TA_LEFT,
            spaceAfter=1.2 * mm,
        ),
        "cell": ParagraphStyle(
            "cell",
            fontName=_FONT,
            fontSize=8.4,
            leading=11,
            textColor=_INK,
        ),
        "cell_b": ParagraphStyle(
            "cell_b",
            fontName=_FONT_BOLD,
            fontSize=8.4,
            leading=11,
            textColor=_INK,
        ),
        "th": ParagraphStyle(
            "th",
            fontName=_FONT_BOLD,
            fontSize=8,
            leading=10.5,
            textColor=_INK,
        ),
        "footer": ParagraphStyle(
            "footer",
            fontName=_FONT,
            fontSize=7.6,
            leading=9.5,
            textColor=_MUTED,
            alignment=TA_RIGHT,
        ),
        "verdict": ParagraphStyle(
            "verdict",
            fontName=_FONT_BOLD,
            fontSize=11,
            leading=14,
            textColor=_INK,
            spaceAfter=1.2 * mm,
        ),
    }


def _story(report: dict, styles: dict, generated: datetime) -> list:
    area = report.get("area") or {}
    shape = report.get("shape") or {}
    zoning = report.get("zoning") or {}
    story: list = []
    precinct = report.get("precinct") or "brak obrębu"
    number = report.get("parcel_number") or ""
    story.append(Paragraph("RAPORT PDF DZIAŁKI", styles["kicker"]))
    summary = str(report.get("ai_summary") or "").strip()
    if not summary and report.get("teryt"):
        try:
            from app.ai import cached_summary

            summary = cached_summary(str(report.get("teryt")), report.get("analyzed_at")) or ""
        except Exception:
            summary = ""
    if summary:
        story.append(Paragraph("Podsumowanie", styles["h2"]))
        story.append(Paragraph(escape(summary), styles["body"]))
    story.append(Paragraph(escape(f"{precinct} {number}".strip()), styles["h1"]))
    story.append(
        Paragraph(
            escape(
                " · ".join(
                    part
                    for part in (
                        f"TERYT {report.get('teryt')}" if report.get("teryt") else None,
                        report.get("commune"),
                        report.get("county"),
                        report.get("voivodeship"),
                    )
                    if part
                )
            )
            or "brak danych lokalizacji",
            styles["body"],
        )
    )
    analyzed = _format_dt(report.get("analyzed_at"))
    story.append(
        Paragraph(
            f"Data analizy: {escape(analyzed)}. Raport wygenerowano: {escape(_format_dt(generated))}.",
            styles["small"],
        )
    )

    story.append(Paragraph("Tożsamość działki", styles["h2"]))
    story.append(
        _kv_table(
            [
                ("TERYT", report.get("teryt") or "brak danych"),
                ("Obręb", report.get("precinct") or "brak danych"),
                ("Numer działki", report.get("parcel_number") or "brak danych"),
                ("Gmina", report.get("commune") or "brak danych"),
                ("Powiat", report.get("county") or "brak danych"),
                ("Województwo", report.get("voivodeship") or "brak danych"),
                ("Powierzchnia ewidencyjna", _m2(area.get("ewid_m2"))),
                ("Powierzchnia z geometrii", _m2(area.get("geom_m2"))),
                (
                    "Zwartość kształtu",
                    _plain(shape.get("compactness"), comma=True)
                    + (
                        f" — {shape.get('compactness_label')}"
                        if shape.get("compactness_label")
                        else ""
                    ),
                ),
                (
                    "Węższy bok",
                    _meters(shape.get("min_width_m")),
                ),
                (
                    "Dłuższy bok",
                    _meters(shape.get("max_length_m")),
                ),
            ],
            styles,
        )
    )
    geoportal = report.get("geoportal_url")
    if geoportal:
        story.append(
            Paragraph(
                f'Geoportal: <link href="{escape(geoportal)}" color="blue">{escape(_short_url(geoportal))}</link>',
                styles["small"],
            )
        )

    map_png, has_basemap = render_parcel_map_with_meta(report)
    map_block = [Paragraph("Mapa działki", styles["h2"])]
    if map_png:
        map_block.append(Image(io.BytesIO(map_png), width=178 * mm, height=123 * mm))
        if has_basemap:
            caption = (
                "Obrys działki z geometrii ULDK na ortofotomapie GUGiK i granicach ewidencyjnych KIEG. "
                "Kolory stref pochodzą z przecięcia z MPZP i planem ogólnym. Legenda, skala i północ są na rysunku."
            )
        else:
            caption = (
                "Obrys działki z geometrii ULDK. Podkład ortofotomapy nie został pobrany. "
                "Kolory stref pochodzą z przecięcia z MPZP i planem ogólnym. Legenda, skala i północ są na rysunku."
            )
        map_block.append(Paragraph(caption, styles["small"]))
    else:
        map_block.append(
            Paragraph(
                "Mapy nie dołączono, bo w zapisanym prześwietleniu nie ma geometrii działki. "
                "Pozostałe liczby raportu pochodzą z tej analizy.",
                styles["body"],
            )
        )
    story.append(KeepTogether(map_block))

    story.extend(_planning_section(report, styles))
    story.extend(_verdict_section(report, styles))
    story.extend(_rcn_section(report, styles))
    story.extend(_utilities_section(report, styles))
    story.extend(_risks_section(report, styles))
    story.extend(_asking_section(report, styles))
    story.extend(_surroundings_section(report, styles))
    story.extend(_method_section(report, styles))
    story.extend(_sources_section(report, styles, generated))
    return story


def _planning_section(report: dict, styles: dict) -> list:
    mpzp = report.get("mpzp") or {}
    plan = report.get("plan_ogolny") or {}
    zoning = report.get("zoning") or {}
    intro = Paragraph(
        f"MPZP: {_yes_no(mpzp.get('has_mpzp'))}. "
        f"Symbole MPZP: {escape(str(mpzp.get('symbol') or 'brak danych'))}.",
        styles["body"],
    )
    story = [KeepTogether([Paragraph("Planowanie: MPZP, plan ogólny i OUZ", styles["h2"]), intro])]

    rows_src = _plan_zone_rows(zoning, mpzp, plan)
    if rows_src:
        header = [
            Paragraph("Źródło", styles["th"]),
            Paragraph("Symbol", styles["th"]),
            Paragraph("Przeznaczenie", styles["th"]),
            Paragraph("Powierzchnia", styles["th"]),
            Paragraph("Udział", styles["th"]),
        ]
        rows = [header]
        for zone in rows_src:
            rows.append(
                [
                    Paragraph(escape(zone["source_label"]), styles["cell"]),
                    Paragraph(escape(str(zone.get("code") or zone.get("symbol") or "strefa")), styles["cell_b"]),
                    Paragraph(escape(str(zone.get("description") or zone.get("class_label") or "")), styles["cell"]),
                    Paragraph(_nbsp(_m2(zone.get("area_m2"))), styles["cell"]),
                    Paragraph(_nbsp(_pct(zone.get("pct"))), styles["cell"]),
                ]
            )
        story.append(_data_table(rows, [32 * mm, 24 * mm, 68 * mm, 30 * mm, 24 * mm]))
    elif zoning.get("summary") or zoning.get("note"):
        story.append(Paragraph(_humanize(str(zoning.get("summary") or zoning.get("note"))), styles["body"]))
    else:
        story.append(Paragraph("Strefy planu: brak danych.", styles["body"]))

    story.append(Paragraph(f"Obszar uzupełnienia zabudowy: {escape(_ouz_text(plan, zoning))}.", styles["body"]))
    story.append(Paragraph(_humanize(_mpzp_coverage_text(report)), styles["body"]))
    story.append(
        Paragraph(
            "Częściowe pokrycie OUZ nie oznacza, że cała działka leży w tym obszarze. To nie jest decyzja o warunkach zabudowy.",
            styles["small"],
        )
    )
    return story


def _plan_zone_rows(zoning: dict, mpzp: dict, plan: dict) -> list[dict]:
    rows = []
    pog = zoning.get("pog_zones") or plan.get("zones") or []
    mpzp_zones = zoning.get("mpzp_zones") or mpzp.get("zones") or []
    for zone in pog:
        if not _zone_intersects(zone):
            continue
        item = dict(zone)
        item["source_label"] = "plan ogólny"
        rows.append(item)
    for zone in mpzp_zones:
        if not _zone_intersects(zone):
            continue
        item = dict(zone)
        item["source_label"] = "MPZP"
        rows.append(item)
    if rows:
        return rows
    for zone in zoning.get("zones") or []:
        if not _zone_intersects(zone):
            continue
        item = dict(zone)
        source = zone.get("source")
        item["source_label"] = "MPZP" if source == "mpzp" else "plan ogólny" if source == "pog" else "plan"
        rows.append(item)
    return rows


def _zone_intersects(zone: dict) -> bool:
    area = zone.get("area_m2")
    try:
        return area is None or float(area) > 0.5
    except (TypeError, ValueError):
        return True


def _verdict_section(report: dict, styles: dict) -> list:
    verdict = report.get("verdict") or {}
    refreshed = refresh_verdict_wording(verdict) or {}
    label = refreshed.get("label") or verdict.get("summary") or "brak danych"
    reason = _rewrite_verdict(verdict.get("reason") or verdict.get("detail") or "", report)
    block = [Paragraph("Werdykt", styles["h2"]), Paragraph(escape(str(label)), styles["verdict"])]
    if reason:
        block.append(Paragraph(_humanize(reason), styles["body"]))
    else:
        block.append(Paragraph("Pełnego uzasadnienia werdyktu nie zapisano.", styles["body"]))
    story = [KeepTogether(block)]
    subdivision = report.get("subdivision") or {}
    if subdivision.get("note"):
        story.append(Paragraph(_humanize(str(subdivision["note"])), styles["small"]))
    return story


def _rcn_section(report: dict, styles: dict) -> list:
    valuation = report.get("valuation") or {}
    zone_rcn = report.get("zone_rcn") or {}
    zoning = report.get("zoning") or {}
    radius = valuation.get("radius_m") or RCN_RADIUS_M
    months = valuation.get("months") or RCN_MONTHS
    intro = Paragraph(
        f"Promień wyszukiwania: {_humanize(_meters(radius))}. "
        f"Okres: {_plain(months)} miesięcy. "
        "Mediana ogólna i mediany stref korzystają z różnych zbiorów transakcji, dlatego liczby się różnią.",
        styles["body"],
    )
    story = [KeepTogether([Paragraph("Rejestr Cen Nieruchomości", styles["h2"]), intro])]
    story.append(Paragraph(_humanize(_rcn_count_text(report)), styles["small"]))

    weighted = (zone_rcn.get("estimate") or None) or _zone_weighted_from_report(zoning, zone_rcn)
    overall = valuation.get("value_median")
    headline = report.get("headline") or _headline_from_report(valuation, weighted)
    if headline and headline.get("mode") == "two_methods":
        story.append(
            Paragraph(
                f"Szacowana wartość: ok. {_plain(headline.get('low_tys'))}–{_plain(headline.get('high_tys'))} tys. zł.",
                styles["body"],
            )
        )
        if headline.get("note"):
            story.append(Paragraph(_humanize(_current_headline_note(str(headline["note"]))), styles["body"]))
        spread = _spread_sentence(valuation)
        if spread:
            story.append(Paragraph(_humanize(spread), styles["body"]))
    elif headline:
        rows = [
            ("Szacowana wartość", f"{_money(headline.get('value_median'))} zł"),
            (
                "Widełki tej wyceny",
                f"{_money(headline.get('value_low'))} – {_money(headline.get('value_high'))} zł",
            ),
        ]
        story.append(_kv_table(rows, styles))
        if headline.get("note"):
            story.append(Paragraph(_humanize(str(headline["note"])), styles["body"]))
    elif not valuation.get("ready"):
        story.append(
            Paragraph(
                escape(
                    valuation.get("empty_note")
                    or "Widełki RCN: brak danych (za mało porównywalnych transakcji)."
                ),
                styles["body"],
            )
        )
    table = _comparable_table(valuation, styles)
    if table is not None:
        story.append(KeepTogether([Paragraph("Najbliższe porównywalne transakcje", styles["body"]), table]))
    story.append(Paragraph(_humanize(DISCLAIMER), styles["small"]))
    if valuation.get("spread_note"):
        note = str(valuation["spread_note"]).replace(
            "patrz na tabelę, nie tylko na jedną liczbę.",
            "warto zestawić ją z tabelą najbliższych sprzedaży, nie tylko z jedną liczbą.",
        )
        story.append(Paragraph(_humanize(note), styles["small"]))
    return story


def _current_headline_note(note: str) -> str:
    return note.replace("po średniej stawce z okolicy", "po typowej (środkowej) stawce z okolicy")


def _spread_sentence(valuation: dict) -> str | None:
    low = valuation.get("p25_per_m2")
    high = valuation.get("p75_per_m2")
    if low is None or high is None:
        return None
    return (
        f"Połowa transakcji w okolicy mieściła się w przedziale {_rate(low)}–{_rate(high)} zł/m²."
    )


def _surroundings_section(report: dict, styles: dict) -> list:
    data = report.get("surroundings") or {}
    story = [Paragraph("Położenie i okolica", styles["h2"])]
    if not data.get("available"):
        story.append(Paragraph(escape(data.get("note") or "Danych o okolicy nie pobrano."), styles["body"]))
        return story
    story.append(Paragraph(escape(data.get("note") or "Odległości są w linii prostej od obrysu działki."), styles["small"]))
    rows = []
    labels = {
        "expressway": "Wjazd na drogę ekspresową",
        "national_road": "Droga krajowa",
        "regional_road": "Droga wojewódzka",
        "bus_stop": "Przystanek autobusowy",
        "rail": "Kolej",
        "shop": "Sklep",
        "school": "Szkoła",
        "kindergarten": "Przedszkole",
        "clinic": "Przychodnia",
        "pharmacy": "Apteka",
        "settlement": "Zabudowa",
        "town": "Miasto",
        "forest": "Las",
        "water": "Woda",
        "park": "Teren zielony",
    }
    from app.surroundings import format_distance_m

    for item in data.get("items") or []:
        distance = item.get("distance_label") or format_distance_m(item.get("distance_m"), adjacent=bool(item.get("adjacent")))
        extra = ""
        if item.get("drive_min"):
            extra = f", ok. {item['drive_min']} min jazdy"
        elif item.get("walk_min"):
            extra = f", ok. {item['walk_min']} min pieszo"
        label = item.get("label") or labels.get(item.get("kind"), item.get("kind"))
        rows.append((label, f"{item.get('name') or 'bez nazwy'}, {distance}{extra}"))
    if rows:
        story.append(_kv_table(rows, styles))
    heritage = data.get("heritage") or []
    if heritage:
        bits = [
            f"{item.get('name')} ({item.get('distance_label') or format_distance_m(item.get('distance_m'), adjacent=bool(item.get('adjacent')))})"
            for item in heritage
        ]
        story.append(Paragraph(_humanize("Zabytki i obiekty w promieniu 3 km: " + "; ".join(bits) + "."), styles["body"]))
    if data.get("character"):
        story.append(Paragraph(escape(str(data["character"])), styles["body"]))
    from app.surroundings import render_surroundings_map

    picture = render_surroundings_map(report)
    if picture:
        from PIL import Image as PILImage

        with PILImage.open(io.BytesIO(picture)) as preview:
            aspect = preview.size[1] / max(preview.size[0], 1)
        story.append(Image(io.BytesIO(picture), width=132 * mm, height=132 * mm * aspect))
        story.append(Paragraph("Rysunek pokazuje działkę w środku i ponumerowane obiekty. Podkład: © OpenStreetMap contributors. Odległości na rysunku są orientacyjne.", styles["small"]))
    return story


def _method_section(report: dict, styles: dict) -> list:
    valuation = report.get("valuation") or {}
    zone_rcn = report.get("zone_rcn") or {}
    zoning = report.get("zoning") or {}
    weighted = (zone_rcn.get("estimate") or None) or _zone_weighted_from_report(zoning, zone_rcn)
    story = [Paragraph("Szczegóły metody", styles["h2"])]
    story.append(
        Paragraph(
            "Typowa (środkowa) stawka: połowa porównanych transakcji była tańsza, połowa droższa.",
            styles["small"],
        )
    )
    building = zone_rcn.get("building") or {}
    farm = zone_rcn.get("agricultural") or {}
    if building or farm:
        story.append(
            _kv_table(
                [
                    ("Część budowlana", _zone_median_text(building)),
                    ("Część rolna / niebudowlana", _zone_median_text(farm)),
                ],
                styles,
            )
        )
    if weighted:
        story.append(Paragraph(_humanize(_zone_estimate_sentence(weighted, zoning, zone_rcn)), styles["small"]))
    if valuation.get("ready"):
        story.append(
            Paragraph(
                _humanize(
                    f"Przy wycenie całej działki środkowa stawka wynosi {_rate(valuation.get('median_per_m2'))} zł/m²."
                ),
                styles["small"],
            )
        )
    return story


def _utilities_section(report: dict, styles: dict) -> list:
    utilities = report.get("utilities") or {}
    gesut = utilities.get("gesut") or {}
    story = [Paragraph("Uzbrojenie terenu", styles["h2"])]
    if not gesut.get("available"):
        story.append(
            Paragraph(
                escape(utilities.get("power_note") or gesut.get("note") or "Uzbrojenie terenu: brak danych."),
                styles["body"],
            )
        )
        story.append(Paragraph("Źródło zapasowe: OpenStreetMap. Dane GESUT były niedostępne.", styles["small"]))
        return story
    rows = [[
        Paragraph("Sieć", styles["th"]),
        Paragraph("Położenie", styles["th"]),
        Paragraph("Odległość", styles["th"]),
        Paragraph("Atrybut", styles["th"]),
    ]]
    labels = {
        "crosses": "przecina działkę",
        "boundary": "wzdłuż granicy, do 5 m",
        "nearby": "w pobliżu, do 100 m",
        "none": "nie znaleziono",
        "unavailable": "dane niedostępne",
    }
    missing = []
    for item in (gesut.get("networks") or {}).values():
        if item.get("status") == "none":
            missing.append(str(item.get("label") or ""))
            continue
        attr = ((item.get("attributes") or {}).get("summary") or (item.get("attributes") or {}).get("label") or "brak danych")
        rows.append([
            Paragraph(escape(str(item.get("label") or "")), styles["cell"]),
            Paragraph(escape(labels.get(item.get("status"), item.get("status") or "")), styles["cell"]),
            Paragraph(_utility_distance(item.get("distance_m")), styles["cell"]),
            Paragraph(escape(str(attr)), styles["cell"]),
        ])
    if len(rows) > 1:
        story.append(_data_table(rows, [42 * mm, 52 * mm, 32 * mm, 52 * mm]))
    if missing:
        story.append(Paragraph("Nie znaleziono: " + ", ".join(missing) + ".", styles["body"]))
    story.append(Paragraph(escape(utilities.get("power_note") or ""), styles["body"]))
    story.append(
        Paragraph(
            "Źródło: KIUT / GESUT. Dane mają charakter informacyjny i nie są mapą do celów projektowych.",
            styles["small"],
        )
    )
    return story


def _risks_section(report: dict, styles: dict) -> list:
    soil = report.get("soil") or {}
    road = report.get("road") or {}
    utilities = report.get("utilities") or {}
    flood = report.get("flood") or {}
    natura = report.get("natura") or {}
    kowr = report.get("kowr") or {}
    neighbors = report.get("neighbors") or {}
    story = [Paragraph("Ryzyka i ograniczenia", styles["h2"])]
    rows = [
        ("Powódź rzeczna (ISOK)", _risk_flag(flood.get("value"), flood.get("note"))),
        ("Natura 2000", _risk_flag(natura.get("value"), natura.get("note"))),
        ("Zasób KOWR", _risk_flag(kowr.get("value"), kowr.get("note"))),
        (
            "Gleby klas I–III",
            _risk_flag(soil.get("has_protected_soil_1_3"), None)
            + (f"; kontur {_soil_contour(soil.get('raw'))}" if soil.get("raw") else ""),
        ),
        (
            "Klasy bonitacyjne",
            _soil_classes(soil),
        ),
        (
            "Najbliższa droga (OpenStreetMap)",
            _meters(road.get("dist_to_public_road_m")),
        ),
        (
            "Styk z drogą",
            "prawdopodobny" if road.get("direct_public_road_access") is True
            else "niepotwierdzony" if road.get("direct_public_road_access") is False
            else "brak danych",
        ),
        (
            "Budynki w 100 m",
            _plain(neighbors.get("count")),
        ),
    ]
    gesut = utilities.get("gesut") or {}
    if not gesut.get("available"):
        rows.append(("Odległość do linii energetycznej (OpenStreetMap)", _meters(utilities.get("dist_to_power_m"))))
        rows.append(("Odległość do wody", _water_text(utilities)))
    story.append(KeepTogether([story.pop(), _kv_table(rows, styles)]))
    story.append(
        Paragraph(
            "Status drogi publicznej wymaga potwierdzenia w starostwie albo w gminie. "
            "Odległość pochodzi z osi drogi w OpenStreetMap, nie z ewidencji dróg.",
            styles["small"],
        )
    )
    notes = [
        flood.get("note"),
        natura.get("note"),
        kowr.get("note"),
    ]
    if not (utilities.get("gesut") or {}).get("available"):
        notes = [utilities.get("note"), utilities.get("power_note"), *notes]
    for note in notes:
        if note:
            story.append(Paragraph(_humanize(str(note)), styles["small"]))
    return story


def _asking_section(report: dict, styles: dict) -> list:
    asking = report.get("asking") or report.get("asking_price") or {}
    price = asking.get("asking_price_pln") if isinstance(asking, dict) else None
    if price is None:
        price = report.get("asking_price_pln")
    story = [Paragraph("Cena ofertowa lub przetargowa", styles["h2"])]
    if price is None:
        story.append(
            Paragraph(
                "Ceny ofertowej ani przetargowej nie zapisano przy tej działce, więc porównania z medianą RCN nie wykonano.",
                styles["body"],
            )
        )
        return story
    story.append(
        _kv_table(
            [
                ("Cena", f"{_money(price)} zł"),
                ("Stawka ofertowa", f"{_rate(asking.get('asking_per_m2'))} zł/m²" if asking.get("asking_per_m2") is not None else "brak danych"),
                (
                    "Różnica względem mediany RCN",
                    _pct(asking.get("discount_pct")) if asking.get("discount_pct") is not None else "brak danych",
                ),
                (
                    "Próg okazji",
                    _pct(asking.get("threshold_pct")) if asking.get("threshold_pct") is not None else "30%",
                ),
            ],
            styles,
        )
    )
    if asking.get("disclaimer"):
        story.append(Paragraph(escape(str(asking["disclaimer"])), styles["small"]))
    else:
        story.append(
            Paragraph(
                "Porównanie ceny z medianą RCN jest orientacyjne i nie przesądza o wartości rynkowej.",
                styles["small"],
            )
        )
    return story


def _sources_section(report: dict, styles: dict, generated: datetime) -> list:
    heading = Paragraph("Źródła", styles["h2"])
    analyzed = _format_dt(report.get("analyzed_at"))
    rows = [[
        Paragraph("Źródło", styles["th"]),
        Paragraph("Stan", styles["th"]),
        Paragraph("Opis", styles["th"]),
    ]]
    seen_details = set()
    for source in report.get("sources") or []:
        name = source.get("name") or source.get("id") or "źródło"
        status = _source_status(source, report)
        detail = _source_detail(source, report)
        if detail in seen_details:
            detail = ""
        if detail:
            seen_details.add(detail)
        link = _SOURCE_LINKS.get(source.get("id") or "")
        name_html = f"<b>{escape(str(name))}</b>"
        if link:
            name_html += f'<br/><link href="{escape(link)}" color="blue">{escape(_short_url(link))}</link>'
        rows.append(
            [
                Paragraph(name_html, styles["cell"]),
                Paragraph(escape(status), styles["cell"]),
                Paragraph(_humanize(detail or "—"), styles["cell"]),
            ]
        )
    geoportal = report.get("geoportal_url")
    if geoportal:
        rows.append(
            [
                Paragraph(
                    f'<b>Geoportal</b><br/><link href="{escape(geoportal)}" color="blue">{escape(_short_url(geoportal))}</link>',
                    styles["cell"],
                ),
                Paragraph("odnośnik", styles["cell"]),
                Paragraph("Podgląd działki w Geoportalu.", styles["cell"]),
            ]
        )
    story = [KeepTogether([heading, _data_table(rows, [52 * mm, 28 * mm, 98 * mm])])] if len(rows) > 1 else [heading]
    if len(rows) <= 1:
        story.append(Paragraph("Lista źródeł nie została zapisana przy analizie.", styles["body"]))
    story.append(
        Paragraph(
            f"Stan danych według zapisanego prześwietlenia z {escape(analyzed)}. "
            f"Raport wygenerowano {escape(_format_dt(generated))}. "
            "Dane mają charakter poglądowy i nie zastępują wypisu z ewidencji, wypisu z planu "
            "ani operatu szacunkowego. Przed decyzją zakupową dokumenty źródłowe sprawdza się w urzędzie.",
            styles["small"],
        )
    )
    return story


def _draw_brand_mark(canvas, x: float, y: float, size: float) -> None:
    """Pełny znak: turkusowy zaokrąglony kwadrat, białe łuki i kropka."""
    canvas.saveState()
    canvas.setFillColor(_BRAND)
    canvas.setStrokeColor(colors.white)
    canvas.setLineWidth(0.7)
    radius = size * 0.24
    canvas.roundRect(x, y, size, size, radius, fill=1, stroke=1)
    canvas.setStrokeColor(colors.white)
    canvas.setFillColor(colors.white)
    canvas.setLineWidth(max(0.7, size * 0.07))
    canvas.setLineCap(1)
    scale = size / 64.0

    def px(sx: float) -> float:
        return x + sx * scale

    def py(sy: float) -> float:
        return y + (64.0 - sy) * scale

    # Łuki SVG są ćwiartkami okręgu wokół kropki (17, 47).
    cx, cy = px(17), py(47)
    for radius_svg in (9.5, 20.0, 30.5):
        r = radius_svg * scale
        canvas.arc(cx - r, cy - r, cx + r, cy + r, 0, 90)
    canvas.circle(cx, cy, 4.0 * scale, fill=1, stroke=0)
    canvas.restoreState()


def _draw_page(canvas, doc, report: dict, generated: datetime) -> None:
    canvas.saveState()
    width, height = A4
    canvas.setFillColor(_BRAND)
    canvas.rect(0, height - 12 * mm, width, 12 * mm, fill=1, stroke=0)
    canvas.setFillColor(colors.white)
    logo_size = 8 * mm
    _draw_brand_mark(canvas, 16 * mm, height - 10.1 * mm, logo_size)
    canvas.setFillColor(colors.white)
    canvas.setFont(_FONT_BOLD, 10)
    canvas.drawString(16 * mm + logo_size + 2.4 * mm, height - 7.6 * mm, "Radar Gruntów")
    canvas.setFont(_FONT, 8)
    canvas.drawRightString(width - 16 * mm, height - 7.6 * mm, "Raport PDF działki")

    canvas.setFillColor(_RULE)
    canvas.rect(0, 0, width, 12 * mm, fill=1, stroke=0)
    canvas.setFillColor(_INK)
    canvas.setFont(_FONT, 7.5)
    contact = f"{public_base_url()}/kontakt"
    canvas.drawString(16 * mm, 6.6 * mm, "Radar Gruntów · dane sprzedawcy:")
    canvas.setFillColor(_BRAND)
    canvas.drawString(78 * mm, 6.6 * mm, contact)
    canvas.linkURL(contact, (78 * mm, 5.4 * mm, 145 * mm, 9.2 * mm), relative=0)
    canvas.setFillColor(_INK)
    canvas.setFont(_FONT, 7.5)
    canvas.drawRightString(
        width - 16 * mm,
        6.6 * mm,
        f"{_format_dt(generated)}  ·  strona {doc.page}",
    )
    canvas.restoreState()


def _kv_table(rows: list[tuple[str, str]], styles: dict) -> Table:
    data = [
        [Paragraph(escape(label), styles["cell_b"]), Paragraph(_cell_text(value), styles["cell"])]
        for label, value in rows
    ]
    table = Table(data, colWidths=[62 * mm, 116 * mm])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), _HEAD_BG),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LINEBELOW", (0, 0), (-1, -2), 0.2, _RULE),
            ]
        )
    )
    return table


def _data_table(rows: list, widths: list) -> Table:
    table = Table(rows, colWidths=widths, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), _HEAD_BG),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("GRID", (0, 0), (-1, -1), 0.2, _RULE),
            ]
        )
    )
    return table


def _asking_comparison(report: dict) -> dict | None:
    if report.get("asking"):
        return report["asking"]
    teryt = report.get("teryt")
    if not teryt:
        return None
    try:
        from app.db import latest_asking_input
        from app.valuation import asking_context, compare_asking_price

        stored = latest_asking_input(teryt)
        if not stored:
            return None
        context = asking_context(report)
        comparison = compare_asking_price(
            stored["asking_price_pln"],
            area_m2=context.get("area_m2"),
            median_per_m2=context.get("median_per_m2"),
            valuation_ready=bool(context.get("valuation_ready")),
            threshold_pct=stored.get("threshold_pct") or 30,
        )
        comparison["asking_price_pln"] = stored["asking_price_pln"]
        return comparison
    except Exception:
        return None


def _ouz_text(plan: dict, zoning: dict) -> str:
    ouz_m2 = zoning.get("ouz_m2")
    if ouz_m2 is None:
        ouz_m2 = plan.get("ouz_m2")
    ouz_pct = zoning.get("ouz_pct")
    if ouz_pct is None:
        ouz_pct = plan.get("ouz_pct")
    if ouz_m2 is None and plan.get("in_ouz") is None and zoning.get("in_ouz") is None:
        return plan.get("note") or "brak danych"
    try:
        area = float(ouz_m2 or 0)
    except (TypeError, ValueError):
        area = 0.0
    try:
        pct = None if ouz_pct is None else float(ouz_pct)
    except (TypeError, ValueError):
        pct = None
    if area <= 1 and (pct is None or pct <= 0):
        if plan.get("in_ouz") is False or zoning.get("in_ouz") is False:
            return "poza obszarem uzupełnienia zabudowy albo brak potwierdzenia"
        return "brak obszaru uzupełnienia zabudowy na działce"
    pct_bit = f" ({_pct(pct)} powierzchni działki)" if pct is not None else ""
    if pct is not None and pct >= 99.5:
        return f"cała działka, {_m2(area)}{pct_bit}"
    return f"{_m2(area)}{pct_bit}; pozostała część działki jest poza OUZ"


def _zone_median_text(item: dict) -> str:
    n = item.get("n")
    if item.get("ready") and item.get("median_per_m2") is not None:
        count = f", {_plain(n)} {_trans_word(int(n))}" if n is not None else ""
        fallback = f", {_fallback_plain(item.get('fallback'))}" if item.get("fallback") else ""
        return f"{_rate(item.get('median_per_m2'))} zł/m²{count}{fallback}"
    if n:
        return f"brak mediany ({_plain(n)} {_trans_word(int(n))}; potrzeba co najmniej 5)"
    return item.get("empty_note") or "brak danych"


def _risk_flag(value, note: str | None) -> str:
    label = _yes_no(value)
    return label


def _yes_no(value) -> str:
    if value is True:
        return "tak"
    if value is False:
        return "nie"
    return "brak danych"


def _m2(value) -> str:
    number = _as_float(value)
    if number is None:
        return "brak danych"
    return f"{_group_int(round(number))}{_NBSP}m²"


def _utility_distance(value) -> str:
    number = _as_float(value)
    if number is None:
        return "—"
    if abs(number) < 0.05:
        return f"0{_NBSP}m"
    return _nbsp(_meters(number))


def _meters(value) -> str:
    number = _as_float(value)
    if number is None:
        return "brak danych"
    if abs(number) < 0.05:
        return "przecina działkę"
    if abs(number - round(number)) < 0.05:
        return f"{_group_int(round(number))}{_NBSP}m"
    return f"{_decimal(number, 1)}{_NBSP}m"


def _rate(value) -> str:
    number = _as_float(value)
    if number is None:
        return "brak"
    return _decimal(number, 2)


def _money(value) -> str:
    number = _as_float(value)
    if number is None:
        return "brak"
    if abs(number - round(number)) < 0.001:
        return _group_int(round(number))
    whole, frac = f"{number:.2f}".split(".")
    sign = ""
    if whole.startswith("-"):
        sign = "-"
        whole = whole[1:]
    return sign + _group_int(int(whole)) + "," + frac


def _pct(value) -> str:
    number = _as_float(value)
    if number is None:
        return "brak danych"
    if abs(number - round(number)) < 0.05:
        return f"{_group_int(round(number))}%".replace("%", _NBSP + "%")
    return f"{_decimal(number, 1)}{_NBSP}%"


def _plain(value, *, comma: bool = False) -> str:
    if value is None or value == "":
        return "brak danych"
    number = _as_float(value)
    if number is None:
        return str(value)
    if comma:
        return _decimal(number, 3).rstrip("0").rstrip(",")
    if abs(number - round(number)) < 0.001:
        return _group_int(round(number))
    return _decimal(number, 2)


def _decimal(number: float, digits: int) -> str:
    text = f"{number:.{digits}f}"
    whole, frac = text.split(".")
    sign = ""
    if whole.startswith("-"):
        sign = "-"
        whole = whole[1:]
    return sign + _group_int(int(whole)) + "," + frac


def _group_int(value: int) -> str:
    sign = "-" if value < 0 else ""
    digits = str(abs(int(value)))
    groups = []
    while digits:
        groups.append(digits[-3:])
        digits = digits[:-3]
    return sign + _NBSP.join(reversed(groups))


def _as_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _format_dt(value) -> str:
    moment = _parse_dt(value)
    if moment is None:
        return "brak danych"
    local = moment.astimezone(_WARSAW)
    month = _MONTHS[local.month - 1]
    return f"{local.day} {month} {local.year}, {local:%H:%M}"


def _parse_dt(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _trans_word(count: int) -> str:
    n10 = count % 10
    n100 = count % 100
    if count == 1:
        return "transakcja"
    if 12 <= n100 <= 14:
        return "transakcji"
    if 2 <= n10 <= 4:
        return "transakcje"
    return "transakcji"


def _nbsp(text: str) -> str:
    """Scala krótkie wartości tabeli, żeby liczba nie odrywała się od jednostki."""
    return str(text or "").replace(" ", _NBSP)


def _cell_text(value) -> str:
    text = escape(str(value))
    if len(str(value)) <= 32:
        return _nbsp(text)
    return _humanize(text)


def _humanize(text: str) -> str:
    value = str(text or "")
    value = re.sub(r"(\d+)\.(\d+)\s*%", r"\1,\2%", value)
    value = value.replace("power=line", "linia wysokiego napięcia")
    value = value.replace("minor_line", "linia średniego lub niskiego napięcia")
    value = value.replace("power=cable", "kabel energetyczny")
    value = value.replace("cable", "kabel energetyczny")
    def _group_plain(match: re.Match) -> str:
        number = int(match.group(1))
        if 1900 <= number <= 2100:
            return match.group(1)
        return _group_int(number)

    value = re.sub(r"(?<![\d_./])(\d{4,})(?=\s*m)", lambda m: _group_int(int(m.group(1))), value)
    value = re.sub(r"(?<![\d_./])(\d{4,})(?![\d_./])", _group_plain, value)
    value = re.sub(r"(\d)[ \u00a0](\d{3})(?!\d)", lambda m: m.group(1) + _NBSP + m.group(2), value)
    value = re.sub(r"(\d)[ \u00a0]?(m²)", lambda m: m.group(1) + _NBSP + "m²", value)
    value = re.sub(r"(\d)[ \u00a0]?(m)\b", lambda m: m.group(1) + _NBSP + "m", value)
    value = re.sub(r"(\d)[ \u00a0]?(zł)", lambda m: m.group(1) + _NBSP + "zł", value)
    return value


def _rewrite_verdict(reason: str, report: dict) -> str:
    text = str((refresh_verdict_wording({"reason": reason}) or {}).get("reason") or "")
    asking = report.get("asking") or {}
    if asking.get("asking_price_pln") or report.get("asking_price_pln"):
        text = text.replace(
            "Cena ofertowa nie jest porównywana, bo jej nie ma albo mediany RCN nie da się policzyć.",
            "Cenę ofertową porównano z medianą RCN w osobnej sekcji.",
        )
    else:
        text = text.replace(
            "Cena ofertowa nie jest porównywana, bo jej nie ma albo mediany RCN nie da się policzyć.",
            "Ceny ofertowej nie podano, więc nie porównano jej z medianą RCN.",
        )
    text = text.replace(
        "To nie oznacza, że działka dostanie warunki zabudowy. To nie jest decyzja o warunkach zabudowy.",
        "To nie jest decyzja o warunkach zabudowy.",
    )
    text = text.replace("jest styk z drogą", "styk z drogą jest prawdopodobny")
    return " ".join(text.split())


def _rcn_count_text(report: dict) -> str:
    valuation = report.get("valuation") or {}
    zone_rcn = report.get("zone_rcn") or {}
    records = valuation.get("rcn_records")
    grouped = valuation.get("grouped_deals")
    source = next((item for item in (report.get("sources") or []) if item.get("id") == "rcn"), {})
    detail = source.get("detail") or ""
    if records is None:
        match = re.search(r"Pobrano (\d+) rekordów", detail)
        if match:
            records = int(match.group(1))
    if grouped is None:
        match = re.search(r"zostało (\d+)", detail)
        if match:
            grouped = int(match.group(1))
    capped = valuation.get("rcn_capped")
    if capped is None and records == 500:
        capped = True
    parts = []
    if records is not None:
        parts.append(f"Z rejestru pobrano {_plain(records)} rekordów działek.")
    if grouped is not None:
        parts.append(f"Po złożeniu transakcji w promieniu zostało {_plain(grouped)}.")
    if valuation.get("comparable_count") is not None:
        parts.append(
            f"Po filtrach wolnego rynku i gruntu niezabudowanego zostało {_plain(valuation.get('comparable_count'))}."
        )
    if valuation.get("n") is not None:
        parts.append(
            f"Mediana ogólna korzysta z {_plain(valuation.get('n'))} {_trans_word(int(valuation.get('n') or 0))} "
            "o podobnej powierzchni."
        )
    classified = zone_rcn.get("classified")
    if classified is not None:
        parts.append(
            f"Do stref planu przypisano {_plain(classified)} transakcji; "
            "mediana strefy wymaga co najmniej 5 sprzedaży."
        )
    if capped:
        matched = valuation.get("rcn_matched")
        extra = f" Usługa zgłosiła {_plain(matched)} obiektów." if matched else ""
        parts.append(
            "Próbka RCN w tym prześwietleniu została ograniczona limitem pobierania, "
            "więc mediany nie obejmują wszystkich obiektów z okolicy." + extra
        )
    return " ".join(parts) or "Liczby transakcji nie zapisano przy analizie."


def _zone_weighted_from_report(zoning: dict, zone_rcn: dict) -> dict | None:
    from app.valuation import zone_weighted_estimate

    return zone_weighted_estimate(zoning, zone_rcn)


def _estimate_gap(left, right) -> float | None:
    a = _as_float(left)
    b = _as_float(right)
    if a is None or b is None or b == 0:
        return None
    return abs(a - b) / abs(b)


def _zone_estimate_sentence(weighted: dict, zoning: dict, zone_rcn: dict) -> str:
    bits = []
    labels = {"building": "część budowlana", "agricultural": "część rolna"}
    for part in weighted.get("parts") or []:
        bits.append(
            f"{labels.get(part['key'], part['key'])} {_m2(part['area_m2'])} × "
            f"{_rate(part['median_per_m2'])} zł/m²"
        )
    return "Wycena według przeznaczenia sumuje strefy: " + "; ".join(bits) + ". Pas drogowy nie jest wyceniany osobno."


def _mpzp_coverage_text(report: dict) -> str:
    zoning = report.get("zoning") or {}
    area = report.get("area") or {}
    mpzp_zones = zoning.get("mpzp_zones") or []
    covered = sum(float(item.get("area_m2") or 0) for item in mpzp_zones)
    geom = _as_float(zoning.get("parcel_area_m2") or area.get("geom_m2"))
    ewid = _as_float(area.get("ewid_m2"))
    covered_r = None if not covered else sum(int(round(float(item.get("area_m2") or 0))) for item in mpzp_zones)
    geom_r = None if geom is None else int(round(geom))
    rest_raw = None if geom is None else max(0.0, geom - covered)
    rest_r = None if rest_raw is None else int(round(rest_raw))
    bits = []
    if covered_r:
        bits.append(f"MPZP obejmuje {_m2(covered_r)}.")
    if rest_r and rest_r > 1:
        pog = zoning.get("pog_zones") or []
        source = "planu ogólnego" if pog else "braku planu miejscowego"
        bits.append(f"Pozostałe {_m2(rest_r)} nie mają wektorowego MPZP; przeznaczenie tej części pochodzi z {source}.")
    if geom_r is not None and ewid is not None:
        bits.append(
            f"Powierzchnie stref sumują się do powierzchni z geometrii {_m2(geom_r)}, "
            f"a powierzchnia ewidencyjna wynosi {_m2(ewid)}. "
            "Różnica wynika z zaokrąglenia ewidencji do ara i z pomiaru poligonu, nie z pominiętej części działki."
        )
    return " ".join(bits) or "Pokrycia MPZP nie policzono."


def _short_url(url: str) -> str:
    text = str(url or "")
    match = re.match(r"https?://([^/]+)", text)
    return match.group(1) if match else text


def _fallback_plain(label: str | None) -> str:
    mapping = {
        "strefa 0,3–3×": "działki o podobnej powierzchni",
        "strefa 0,2–5×": "działki o zbliżonej powierzchni",
        "powierzchnia całej działki 0,3–3×": "działki o powierzchni podobnej do całej działki",
        "bez filtra powierzchni": "działki bez ograniczenia powierzchni",
    }
    return mapping.get(label or "", label or "")


def _road_comparable(deal: dict) -> bool:
    if deal.get("zone_class") == "road":
        return True
    symbol = str(deal.get("mpzp") or "").upper()
    return symbol.startswith("KD") or "DROGA" in symbol


def _land_type(deal: dict) -> str:
    zone = {
        "building": "budowlana",
        "agricultural": "rolna",
        "road": "droga",
        "other": "inna strefa",
    }.get(deal.get("zone_class") or "")
    if zone:
        return zone
    use = (deal.get("use") or "").strip()
    labels = {
        "gruntyRolne": "grunt rolny",
        "gruntyZabudowaneIZurbanizowane": "grunt zabudowany lub zurbanizowany",
        "gruntyLesne": "grunt leśny",
        "inne": "inny grunt",
    }
    if use in labels:
        return labels[use]
    kind = deal.get("kind") or ""
    if kind == "nieruchomoscGruntowaNiezabudowana":
        return "grunt niezabudowany"
    if kind == "nieruchomoscGruntowaZabudowana":
        return "grunt zabudowany"
    return use or "brak danych"


def _zones_differ_strongly(zone_rcn: dict) -> bool:
    building = _as_float((zone_rcn.get("building") or {}).get("median_per_m2"))
    farm = _as_float((zone_rcn.get("agricultural") or {}).get("median_per_m2"))
    if not building or not farm:
        return False
    high, low = max(building, farm), min(building, farm)
    return low > 0 and high / low >= 2


def _comparable_table(valuation: dict, styles: dict):
    deals = [item for item in (valuation.get("deals") or []) if item.get("in_median") and not _road_comparable(item)]
    if not deals:
        deals = [
            item
            for item in (valuation.get("deals") or [])
            if item.get("price_per_m2") is not None and not _road_comparable(item)
        ]
    deals = sorted(
        deals,
        key=lambda item: (
            item.get("distance_m") is None,
            item.get("distance_m") if item.get("distance_m") is not None else 10**9,
        ),
    )[:8]
    if not deals:
        return None
    rows = [[
        Paragraph("Data", styles["th"]),
        Paragraph("Powierzchnia", styles["th"]),
        Paragraph("Cena za m²", styles["th"]),
        Paragraph("Odległość", styles["th"]),
        Paragraph("Strefa", styles["th"]),
    ]]
    for deal in deals:
        rows.append(
            [
                Paragraph(escape(_deal_date(deal.get("date"))), styles["cell"]),
                Paragraph(_nbsp(_m2(deal.get("area_m2"))), styles["cell"]),
                Paragraph(_nbsp(f"{_rate(deal.get('price_per_m2'))} zł/m²"), styles["cell"]),
                Paragraph(_nbsp(_meters(deal.get("distance_m"))), styles["cell"]),
                Paragraph(escape(_land_type(deal)), styles["cell"]),
            ]
        )
    return _data_table(rows, [28 * mm, 32 * mm, 34 * mm, 28 * mm, 56 * mm])


def _deal_date(value) -> str:
    if not value:
        return "brak danych"
    text = str(value)[:10]
    try:
        year, month, day = text.split("-")
        return f"{int(day)}.{int(month):02d}.{year}"
    except Exception:
        return text


def _headline_from_report(valuation: dict, weighted: dict | None) -> dict | None:
    from app.valuation import customer_headline

    return customer_headline(valuation, weighted)


def _soil_contour(raw) -> str:
    return re.sub(r",\s*", ", ", str(raw or ""))


def _soil_classes(soil: dict) -> str:
    mapping = {
        "I": "I",
        "II": "II",
        "IIA": "IIa",
        "IIB": "IIb",
        "III": "III",
        "IIIA": "IIIa",
        "IIIB": "IIIb",
        "IV": "IV",
        "IVA": "IVa",
        "IVB": "IVb",
        "V": "V",
        "VI": "VI",
    }
    classes = soil.get("classes") or []
    if not classes:
        return "brak danych"
    pretty = [mapping.get(str(item).upper(), str(item)) for item in classes]
    return ", ".join(pretty)


def _water_text(utilities: dict) -> str:
    if utilities.get("dist_to_water_m") is not None:
        return _meters(utilities.get("dist_to_water_m"))
    return "brak danych — usługa uzbrojenia nie podaje odległości do wodociągu"


def _source_status(source: dict, report: dict) -> str:
    source_id = source.get("id")
    raw = (source.get("status") or "").lower()
    detail = (source.get("detail") or "").lower()
    if source_id == "mpzp" and ("nie ma obiektu" in detail or "brak wyniku" in detail):
        zoning = report.get("zoning") or {}
        if zoning.get("mpzp_zones"):
            return "pobrano z WFS gminy"
        return "brak danych"
    if source_id == "plan_ogolny" and (report.get("zoning") or {}).get("pog_zones"):
        return "pobrano z WFS gminy"
    if raw in {"partial", "częściowy", "czesciowy"}:
        return "częściowy"
    if raw in {"ok", "pobrano"}:
        return "pobrano"
    if raw in {"empty", "brak danych"}:
        return "brak danych"
    if raw in {"error", "niedostępne"}:
        return "niedostępne"
    return source.get("status") or "brak danych"


def _source_detail(source: dict, report: dict) -> str:
    source_id = source.get("id")
    detail = source.get("detail") or ""
    if source_id == "mpzp":
        zoning = report.get("zoning") or {}
        if zoning.get("mpzp_zones"):
            return "Krajowa usługa nie zwróciła obiektu w punkcie. Przeznaczenie policzono z gminnego WFS MPZP."
        return "Krajowa usługa MPZP nie zwróciła obiektu w tym punkcie."
    if source_id == "plan_ogolny":
        zoning = report.get("zoning") or {}
        if zoning.get("pog_zones"):
            return (
                "Krajowa usługa WMS nie zwróciła strefy w punkcie środkowym. "
                "Strefy planu ogólnego i OUZ pochodzą z gminnego WFS."
            )
        return "Nie ustalono stref planu ogólnego ani obszaru uzupełnienia zabudowy."
    if source_id == "rcn":
        return _rcn_count_text(report)
    if source_id == "osm":
        return _humanize(detail.replace("Budynki:", "Budynki OSM:"))
    if source_id == "zoning":
        return "Przecięcie działki ze strefami planu ogólnego i MPZP z usług gminy."
    if source_id == "kiut":
        gesut = ((report.get("utilities") or {}).get("gesut") or {})
        if gesut.get("available"):
            return gesut.get("note") or "Sprawdzono sieci GESUT na całej działce i w promieniu 100 m."
        if gesut:
            return gesut.get("note") or "Sprawdzenie sieci GESUT na działce nie powiodło się."
        return "Uzbrojenie sprawdzono w usłudze KIUT / GESUT."
    if source_id == "kieg":
        return "Kontur klasoużytków i powierzchnia ewidencyjna."
    if source_id == "uldk":
        return "Identyfikator, obręb i geometria działki."
    return _humanize(detail)
