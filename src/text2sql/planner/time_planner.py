"""Resolve user calendar periods into half-open local DATETIME intervals."""

from calendar import monthrange
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from text2sql.core.config import get_settings
from text2sql.planner.query_ir import TimeOffset, TimeRange, TimeUnit

type Window = tuple[datetime, datetime]


def business_today() -> date:
    return datetime.now(ZoneInfo(get_settings().business_timezone)).date()


def _shift(day: date, unit: TimeUnit, n: int) -> date:
    if unit in ("DAY", "WEEK"):
        return day + timedelta(days=n * (7 if unit == "WEEK" else 1))
    months = n * {"MONTH": 1, "QUARTER": 3, "YEAR": 12}[unit]
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def _floor(day: date, unit: TimeUnit) -> date:
    if unit == "DAY":
        return day
    if unit == "WEEK":
        return day - timedelta(days=day.weekday())
    width = {"MONTH": 1, "QUARTER": 3, "YEAR": 12}[unit]
    return date(day.year, 1 + ((day.month - 1) // width) * width, 1)


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min)


def resolve_time_range(spec: TimeRange, as_of: date) -> Window | None:
    if spec.type == "ALL":
        return None
    if spec.type == "ABSOLUTE":
        if spec.start is None or spec.end is None or spec.start >= spec.end:
            raise ValueError("INVALID_TIME_RANGE")
        return _midnight(spec.start), _midnight(spec.end)
    if not spec.unit:
        raise ValueError("INVALID_TIME_RANGE")
    try:
        if spec.type == "PREVIOUS_PERIOD":
            current = _floor(as_of, spec.unit)
            start = _shift(current, spec.unit, -(spec.value or 1))
            end = _shift(start, spec.unit, 1)
        else:
            end = as_of + timedelta(days=1)
            start = (
                _floor(as_of, spec.unit)
                if spec.type == "CALENDAR_TO_DATE"
                else _shift(end, spec.unit, -(spec.value or 1))
            )
        return _midnight(start), _midnight(end)
    except (OverflowError, ValueError) as exc:
        raise ValueError("INVALID_TIME_RANGE") from exc


def shift_window(window: Window, offset: TimeOffset) -> Window:
    def move(bound: datetime) -> datetime:
        return _midnight(_shift(bound.date(), offset.unit, offset.value))

    try:
        return move(window[0]), move(window[1])
    except (OverflowError, ValueError) as exc:
        raise ValueError("INVALID_TIME_RANGE") from exc
