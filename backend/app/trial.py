"""7-dniowy okres próbny bez płatności."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TRIAL_DAYS = 7
_WARSAW = ZoneInfo("Europe/Warsaw")


def trial_window(now: datetime | None = None) -> tuple[datetime, datetime]:
    start = _aware(now or datetime.now(timezone.utc))
    return start, start + timedelta(days=TRIAL_DAYS)


def trial_status(
    started_at: datetime | None,
    ends_at: datetime | None,
    now: datetime | None = None,
) -> dict:
    """Stan okresu próbnego do pokazania w interfejsie i do decyzji o wysyłce."""
    current = _aware(now or datetime.now(timezone.utc))
    started = _aware(started_at) if started_at is not None else None
    ends = _aware(ends_at) if ends_at is not None else None
    if started is None or ends is None:
        return {
            "state": "none",
            "active": False,
            "days_remaining": 0,
            "started_at": None,
            "ends_at": None,
            "message": "Okres próbny jeszcze się nie rozpoczął.",
        }
    if current >= ends:
        return {
            "state": "ended",
            "active": False,
            "days_remaining": 0,
            "started_at": started.isoformat(),
            "ends_at": ends.isoformat(),
            "message": "Okres próbny się zakończył. Powiadomienia o okazjach nie są wysyłane.",
        }
    seconds = (ends - current).total_seconds()
    days = max(1, math.ceil(seconds / 86400))
    return {
        "state": "active",
        "active": True,
        "days_remaining": days,
        "started_at": started.isoformat(),
        "ends_at": ends.isoformat(),
        "message": f"Okres próbny jest aktywny. {days_left_phrase(days)} (do {_pl_date(ends)}).",
    }


def days_left_phrase(days: int) -> str:
    n = abs(int(days))
    if n == 1:
        return "został 1 dzień"
    last = n % 10
    hundred = n % 100
    if last in (2, 3, 4) and hundred not in (12, 13, 14):
        return f"zostały {n} dni"
    return f"zostało {n} dni"


def pl_date(moment: datetime) -> str:
    return _aware(moment).astimezone(_WARSAW).strftime("%d.%m.%Y")


def _pl_date(moment: datetime) -> str:
    return pl_date(moment)


def aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _aware(moment: datetime) -> datetime:
    return aware(moment)
