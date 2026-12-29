"""Klasyfikacja ogłoszeń BIP o planie ogólnym, MPZP i studium.

Tytuł albo treść muszą mówić o akcie planowania. Samo „przystąpienie” bez planu
(np. zakup paliwa) nie jest zdarzeniem. Termin uwag i wniosków jest brany tylko
wtedy, gdy da się go odczytać z tekstu.
"""

from __future__ import annotations

import re
from datetime import date

_FOLD = str.maketrans("ąćęłńóśźż", "acelnoszz")

PLAN_HINTS = (
    "plan ogoln",
    "planu ogoln",
    "planie ogoln",
    "planem ogoln",
    " pog",
    "pog ",
    "(pog)",
    "mpzp",
    "miejscow plan",
    "miejscowego planu",
    "miejscowym planie",
    "miejscowych planow",
    "plan zagospodarowania przestrzennego",
    "planu zagospodarowania przestrzennego",
    "studium",
    "suikzp",
    "zintegrowan plan",
    "zpi",
)

EVENT_RULES = (
    ("uchwalenie", ("uchwalen", "uchwala nr", "w sprawie uchwalenia")),
    ("wylozenie", ("wylozen", "wylozenia", "do publicznego wgladu", "publicznego wgladu")),
    ("konsultacje", ("konsultacj", "uwag do projektu", "zbieranie uwag")),
    ("przystapienie", ("przystapien", "przystapieniu", "przystapila", "przystapil")),
)

MONTHS = {
    "stycznia": 1, "lutego": 2, "marca": 3, "kwietnia": 4, "maja": 5, "czerwca": 6,
    "lipca": 7, "sierpnia": 8, "wrzesnia": 9, "pazdziernika": 10, "listopada": 11, "grudnia": 12,
}

DEADLINE_RES = (
    re.compile(
        r"(?:do dnia|do|termin(?:ie)?(?: skladania)?(?: uwag| wnioskow)?[:\s]+)"
        r"\s*(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{4})",
        re.I,
    ),
    re.compile(
        r"(?:do dnia|do)\s+(\d{1,2})\s+(" + "|".join(MONTHS) + r")\s+(\d{4})",
        re.I,
    ),
    re.compile(
        r"(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{4})\s*(?:r\.?)?\s*(?:do godz|–|-|do)\s*",
        re.I,
    ),
)

PENDING_TYPES = {"przystapienie", "wylozenie", "konsultacje"}
PLAN_KINDS = {"pog", "mpzp", "studium", "zpi"}


def fold(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").lower().translate(_FOLD)).strip()


def mentions_plan(text: str | None) -> bool:
    blob = f" {fold(text)} "
    return any(hint in blob for hint in PLAN_HINTS)


def plan_kind(text: str | None) -> str | None:
    blob = fold(text)
    if not blob:
        return None
    if "zintegrowan" in blob or re.search(r"\bzpi\b", blob):
        return "zpi"
    if "plan ogoln" in blob or "planu ogoln" in blob or "planie ogoln" in blob or "planem ogoln" in blob or re.search(r"\bpog\b", blob):
        return "pog"
    if "studium" in blob or "suikzp" in blob:
        return "studium"
    if (
        "mpzp" in blob
        or "miejscow" in blob
        or "zagospodarowania przestrzennego" in blob
        or "zagospodarowaniu przestrzennym" in blob
    ):
        return "mpzp"
    return None


def event_type(text: str | None) -> str | None:
    blob = fold(text)
    if not blob:
        return None
    if "wniosku o uchwalenie" in blob or "wniosek o uchwalenie" in blob:
        return "przystapienie"
    for name, hints in EVENT_RULES:
        if any(hint in blob for hint in hints):
            return name
    return None


def extract_deadline(text: str | None) -> date | None:
    raw = text or ""
    folded = fold(raw)
    for pattern in DEADLINE_RES:
        match = pattern.search(folded) or pattern.search(raw)
        if not match:
            continue
        parsed = _date_from_match(match)
        if parsed:
            return parsed
    window = re.search(
        r"(?:uwag|wnioskow|wgladu|konsultacj).{0,80}?(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{4})",
        folded,
    )
    if window:
        return _safe_date(int(window.group(3)), int(window.group(2)), int(window.group(1)))
    window = re.search(
        r"(?:uwag|wnioskow|wgladu|konsultacj).{0,80}?(\d{1,2})\s+("
        + "|".join(MONTHS)
        + r")\s+(\d{4})",
        folded,
    )
    if window:
        month = MONTHS.get(window.group(2))
        if month:
            return _safe_date(int(window.group(3)), month, int(window.group(1)))
    return None


def classify_announcement(title: str | None, body: str | None = None) -> dict | None:
    """Zwraca rodzaj planu i etap albo None, gdy tekst nie dotyczy procedury planu."""
    blob = " ".join(part for part in (title or "", body or "") if part).strip()
    if not mentions_plan(blob):
        return None
    kind = plan_kind(blob)
    stage = event_type(blob)
    if not kind or not stage:
        return None
    deadline = extract_deadline(blob)
    return {
        "plan_kind": kind,
        "event_type": stage,
        "deadline": deadline.isoformat() if deadline else None,
        "pending": stage in PENDING_TYPES,
        "title": (title or body or "").strip()[:400],
    }


def event_type_label(event_type_code: str | None) -> str:
    return {
        "przystapienie": "przystąpienie do sporządzenia",
        "wylozenie": "wyłożenie do publicznego wglądu",
        "konsultacje": "konsultacje społeczne",
        "uchwalenie": "uchwalenie",
        "dataset_new": "nowy zbiór danych przestrzennych",
        "dataset_changed": "zmiana zbioru danych przestrzennych",
    }.get(event_type_code or "", event_type_code or "zdarzenie")


def plan_kind_label(kind: str | None) -> str:
    return {
        "pog": "plan ogólny",
        "mpzp": "MPZP",
        "studium": "studium",
        "zpi": "zintegrowany plan inwestycyjny",
    }.get(kind or "", kind or "plan")


def _date_from_match(match: re.Match) -> date | None:
    groups = match.groups()
    if len(groups) != 3:
        return None
    first, second, third = groups
    if second.isdigit():
        return _safe_date(int(third), int(second), int(first))
    month = MONTHS.get(fold(second))
    if not month:
        return None
    return _safe_date(int(third), month, int(first))


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None
