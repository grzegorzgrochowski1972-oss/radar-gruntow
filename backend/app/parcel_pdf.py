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
    ListFlowable,
    ListItem,
    PageTemplate,
    Paragraph,
    Table,
    TableStyle,
)

from app.config import (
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
from app.parcel_map import render_parcel_map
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
        author="Ar — Radar gruntów",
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
            spaceBefore=3.2 * mm,
            spaceAfter=1.6 * mm,
        ),
        "body": ParagraphStyle(
            "body",
            fontName=_FONT,
            fontSize=9.5,
            leading=13,
            textColor=_INK,
            alignment=TA_JUSTIFY,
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
            f"Data analizy: {escape(analyzed)}. Raport złożono: {escape(_format_dt(generated))}.",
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
                f'Geoportal: <link href="{escape(geoportal)}" color="blue">{escape(geoportal)}</link>',
                styles["small"],
            )
        )

    map_png = render_parcel_map(report)
    story.append(Paragraph("Mapa działki", styles["h2"]))
    if map_png:
        image = Image(io.BytesIO(map_png), width=178 * mm, height=112 * mm)
        story.append(image)
        story.append(
            Paragraph(
                "Obrys działki z geometrii ULDK. Podkład: ortofotomapa GUGiK i granice ewidencyjne KIEG, "
                "gdy usługi odpowiedziały. Kolory stref pochodzą z przecięcia z MPZP i planem ogólnym.",
                styles["small"],
            )
        )
    else:
        story.append(
            Paragraph(
                "Mapy nie dołączono: brak geometrii albo usługa podkładu nie odpowiedziała. "
                "Pozostałe liczby raportu pochodzą z zapisanego prześwietlenia.",
                styles["body"],
            )
        )

    story.extend(_planning_section(report, styles))
    story.extend(_verdict_section(report, styles))
    story.extend(_rcn_section(report, styles))
    story.extend(_risks_section(report, styles))
    story.extend(_asking_section(report, styles))
    story.extend(_sources_section(report, styles, generated))
    story.append(
        Paragraph(
            "Dane mają charakter poglądowy i nie zastępują wypisu z ewidencji, wypisu z planu "
            "ani operatu szacunkowego. Przed decyzją zakupową dokumenty źródłowe sprawdza się w urzędzie.",
            styles["small"],
        )
    )
    return story


def _planning_section(report: dict, styles: dict) -> list:
    mpzp = report.get("mpzp") or {}
    plan = report.get("plan_ogolny") or {}
    zoning = report.get("zoning") or {}
    story = [Paragraph("Planowanie: MPZP, plan ogólny i OUZ", styles["h2"])]
    story.append(
        Paragraph(
            f"MPZP: {_yes_no(mpzp.get('has_mpzp'))}. "
            f"Symbole MPZP: {escape(str(mpzp.get('symbol') or 'brak danych'))}.",
            styles["body"],
        )
    )
    if mpzp.get("note"):
        story.append(Paragraph(escape(str(mpzp["note"])), styles["small"]))

    zones = zoning.get("zones") or mpzp.get("zones") or plan.get("zones") or []
    if zones:
        header = [
            Paragraph("Symbol", styles["th"]),
            Paragraph("Przeznaczenie", styles["th"]),
            Paragraph("Powierzchnia", styles["th"]),
            Paragraph("Udział", styles["th"]),
        ]
        rows = [header]
        for zone in zones:
            symbol = zone.get("code") or zone.get("symbol") or "strefa"
            desc = zone.get("description") or zone.get("class_label") or ""
            rows.append(
                [
                    Paragraph(escape(str(symbol)), styles["cell_b"]),
                    Paragraph(escape(str(desc)), styles["cell"]),
                    Paragraph(escape(_m2(zone.get("area_m2"))), styles["cell"]),
                    Paragraph(escape(_pct(zone.get("pct"))), styles["cell"]),
                ]
            )
        story.append(_data_table(rows, [32 * mm, 86 * mm, 32 * mm, 28 * mm]))
    elif zoning.get("summary") or zoning.get("note"):
        story.append(Paragraph(escape(str(zoning.get("summary") or zoning.get("note"))), styles["body"]))
    else:
        story.append(Paragraph("Strefy planu: brak danych.", styles["body"]))

    if zoning.get("available"):
        story.append(
            _kv_table(
                [
                    ("Strefa budowlana", _m2(zoning.get("building_m2"))),
                    ("Strefa rolna / niebudowlana", _m2(zoning.get("agricultural_m2"))),
                    ("Droga", _m2(zoning.get("road_m2"))),
                    ("Obszar uzupełnienia zabudowy", _ouz_text(plan, zoning)),
                ],
                styles,
            )
        )
    else:
        story.append(Paragraph(f"Plan ogólny / OUZ: {escape(_ouz_text(plan, zoning))}", styles["body"]))
    if zoning.get("note"):
        story.append(Paragraph(escape(str(zoning["note"])), styles["small"]))
    story.append(
        Paragraph(
            "OUZ opisuje się udziałem powierzchni działki. Częściowe pokrycie nie oznacza, "
            "że cała działka leży w obszarze uzupełnienia zabudowy, i nie jest decyzją o warunkach zabudowy.",
            styles["small"],
        )
    )
    return story


def _verdict_section(report: dict, styles: dict) -> list:
    verdict = report.get("verdict") or {}
    label = verdict.get("label") or verdict.get("summary") or "brak danych"
    reason = verdict.get("reason") or verdict.get("detail") or ""
    story = [Paragraph("Werdykt", styles["h2"]), Paragraph(escape(str(label)), styles["verdict"])]
    if reason:
        story.append(Paragraph(escape(str(reason)), styles["body"]))
    else:
        story.append(Paragraph("Pełnego uzasadnienia werdyktu nie zapisano.", styles["body"]))
    subdivision = report.get("subdivision") or {}
    if subdivision.get("note"):
        story.append(Paragraph(escape(str(subdivision["note"])), styles["small"]))
    return story


def _rcn_section(report: dict, styles: dict) -> list:
    valuation = report.get("valuation") or {}
    zone_rcn = report.get("zone_rcn") or {}
    story = [Paragraph("Rejestr Cen Nieruchomości", styles["h2"])]
    if valuation.get("ready"):
        n = valuation.get("n")
        story.append(
            _kv_table(
                [
                    ("Mediana ogólna", f"{_rate(valuation.get('median_per_m2'))} zł/m²"),
                    ("Liczba transakcji w medianie", _plain(n)),
                    (
                        "Szacunek według mediany",
                        f"{_money(valuation.get('value_median'))} zł",
                    ),
                    (
                        "Widełki wartości",
                        f"{_money(valuation.get('value_low'))} – {_money(valuation.get('value_high'))} zł",
                    ),
                    (
                        "Powierzchnia użyta do wyceny",
                        _m2(valuation.get("area_m2_used")),
                    ),
                ],
                styles,
            )
        )
    else:
        story.append(
            Paragraph(
                escape(
                    valuation.get("empty_note")
                    or "Widełki RCN: brak danych (za mało porównywalnych transakcji)."
                ),
                styles["body"],
            )
        )
        if valuation.get("n") is not None:
            story.append(
                Paragraph(
                    f"Liczba transakcji po filtrach: {escape(_plain(valuation.get('n')))}.",
                    styles["body"],
                )
            )

    building = zone_rcn.get("building") or {}
    farm = zone_rcn.get("agricultural") or {}
    story.append(Paragraph("Mediany według stref", styles["body"]))
    story.append(
        _kv_table(
            [
                (
                    "Część budowlana",
                    _zone_median_text(building),
                ),
                (
                    "Część rolna / niebudowlana",
                    _zone_median_text(farm),
                ),
            ],
            styles,
        )
    )
    if zone_rcn.get("note"):
        story.append(Paragraph(escape(str(zone_rcn["note"])), styles["small"]))
    disclaimer = valuation.get("disclaimer") or DISCLAIMER
    story.append(Paragraph(escape(str(disclaimer)), styles["small"]))
    if valuation.get("spread_note"):
        story.append(Paragraph(escape(str(valuation["spread_note"])), styles["small"]))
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
            + (f"; kontur {soil.get('raw')}" if soil.get("raw") else ""),
        ),
        (
            "Klasy bonitacyjne",
            ", ".join(soil.get("classes") or []) or "brak danych",
        ),
        (
            "Styk z drogą publiczną",
            _yes_no(road.get("direct_public_road_access"))
            + (
                f"; odległość {_meters(road.get('dist_to_public_road_m'))}"
                if road.get("dist_to_public_road_m") is not None
                else ""
            ),
        ),
        (
            "Budynki w 100 m",
            _plain(neighbors.get("count")),
        ),
        (
            "Uzbrojenie KIUT w punkcie",
            _yes_no(utilities.get("kiut_at_point")),
        ),
        (
            "Odległość do linii energetycznej OSM",
            _meters(utilities.get("dist_to_power_m")),
        ),
        (
            "Odległość do wody",
            _meters(utilities.get("dist_to_water_m")),
        ),
    ]
    story.append(_kv_table(rows, styles))
    notes = [
        road.get("note"),
        utilities.get("note"),
        utilities.get("power_note"),
        flood.get("note"),
        natura.get("note"),
        kowr.get("note"),
    ]
    for note in notes:
        if note:
            story.append(Paragraph(escape(str(note)), styles["small"]))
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
    story = [Paragraph("Źródła", styles["h2"])]
    analyzed = _format_dt(report.get("analyzed_at"))
    items = []
    for source in report.get("sources") or []:
        name = source.get("name") or source.get("id") or "źródło"
        status = source.get("status") or ""
        detail = source.get("detail") or ""
        link = _SOURCE_LINKS.get(source.get("id") or "")
        line = f"<b>{escape(str(name))}</b>"
        if status:
            line += f" ({escape(str(status))})"
        if detail:
            line += f" — {escape(str(detail))}"
        if link:
            line += f' · <link href="{escape(link)}" color="blue">{escape(link)}</link>'
        items.append(ListItem(Paragraph(line, styles["small"]), leftIndent=8))
    geoportal = report.get("geoportal_url")
    if geoportal:
        items.append(
            ListItem(
                Paragraph(
                    f'<b>Geoportal</b> · <link href="{escape(geoportal)}" color="blue">{escape(geoportal)}</link>',
                    styles["small"],
                ),
                leftIndent=8,
            )
        )
    if items:
        story.append(ListFlowable(items, bulletType="bullet", start="•", leftIndent=12))
    else:
        story.append(Paragraph("Lista źródeł nie została zapisana przy analizie.", styles["body"]))
    story.append(
        Paragraph(
            f"Stan danych według zapisanego prześwietlenia z {escape(analyzed)}. "
            f"Raport wygenerowano {escape(_format_dt(generated))}.",
            styles["small"],
        )
    )
    return story


def _draw_page(canvas, doc, report: dict, generated: datetime) -> None:
    canvas.saveState()
    width, height = A4
    canvas.setFillColor(_BRAND)
    canvas.rect(0, height - 12 * mm, width, 12 * mm, fill=1, stroke=0)
    canvas.setFillColor(colors.white)
    canvas.setFont(_FONT_BOLD, 10)
    canvas.drawString(16 * mm, height - 7.6 * mm, "Ar — Radar gruntów")
    canvas.setFont(_FONT, 8)
    canvas.drawRightString(width - 16 * mm, height - 7.6 * mm, "Raport PDF działki")

    canvas.setFillColor(_RULE)
    canvas.rect(0, 0, width, 12 * mm, fill=1, stroke=0)
    canvas.setFillColor(_INK)
    canvas.setFont(_FONT, 7.5)
    contact = f"{public_base_url()}/kontakt"
    canvas.drawString(16 * mm, 6.6 * mm, "Dane sprzedawcy:")
    canvas.setFillColor(_BRAND)
    canvas.drawString(42 * mm, 6.6 * mm, contact)
    canvas.linkURL(contact, (42 * mm, 5.4 * mm, 110 * mm, 9.2 * mm), relative=0)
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
        [Paragraph(escape(label), styles["cell_b"]), Paragraph(escape(str(value)), styles["cell"])]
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
        return f"cała działka w obszarze uzupełnienia zabudowy: {_m2(area)}{pct_bit}"
    return (
        f"{_m2(area)}{pct_bit} leży w obszarze uzupełnienia zabudowy; "
        "pozostała część działki jest poza OUZ"
    )


def _zone_median_text(item: dict) -> str:
    n = item.get("n")
    if item.get("ready") and item.get("median_per_m2") is not None:
        count = f", {_plain(n)} {_trans_word(int(n))}" if n is not None else ""
        return f"{_rate(item.get('median_per_m2'))} zł/m²{count}"
    if n:
        return f"brak mediany ({_plain(n)} {_trans_word(int(n))}; potrzeba co najmniej 3)"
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
    return f"{_group_int(round(number))} m²"


def _meters(value) -> str:
    number = _as_float(value)
    if number is None:
        return "brak danych"
    if abs(number - round(number)) < 0.05:
        return f"{_group_int(round(number))} m"
    return f"{_decimal(number, 1)} m"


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
