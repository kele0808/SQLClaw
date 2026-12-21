from datetime import date

import pytest

from text2sql.planner.query_ir import TimeOffset, TimeRange
from text2sql.planner.time_planner import resolve_time_range, shift_window


@pytest.mark.parametrize(
    ("as_of", "spec", "expected"),
    [
        ("2024-02-29", dict(type="RELATIVE", unit="DAY", value=30), ("2024-01-31", "2024-03-01")),
        ("2024-03-30", dict(type="RELATIVE", unit="MONTH", value=1), ("2024-02-29", "2024-03-31")),
        ("2025-01-01", dict(type="CALENDAR_TO_DATE", unit="WEEK"), ("2024-12-30", "2025-01-02")),
        ("2025-06-01", dict(type="CALENDAR_TO_DATE", unit="QUARTER"), ("2025-04-01", "2025-06-02")),
        ("2025-01-01", dict(type="PREVIOUS_PERIOD", unit="MONTH"), ("2024-12-01", "2025-01-01")),
        (
            "2025-01-01",
            dict(type="PREVIOUS_PERIOD", unit="QUARTER", value=2),
            ("2024-07-01", "2024-10-01"),
        ),
        (
            "2025-01-01",
            dict(type="ABSOLUTE", start="2024-02-28", end="2024-03-01"),
            ("2024-02-28", "2024-03-01"),
        ),
        (
            "2025-01-01",
            dict(type="ABSOLUTE", start="2023-12-31", end="2024-01-01"),
            ("2023-12-31", "2024-01-01"),
        ),
    ],
)
def test_calendar(as_of: str, spec: dict[str, object], expected: tuple[str, str]) -> None:
    window = resolve_time_range(TimeRange.model_validate(spec), date.fromisoformat(as_of))
    assert window and tuple(d.date().isoformat() for d in window) == expected
    assert all(d.hour == d.minute == d.second == 0 for d in window)


def test_invalid_absolute_and_offset() -> None:
    day = date(2024, 2, 29)
    with pytest.raises(ValueError, match="INVALID_TIME_RANGE"):
        resolve_time_range(TimeRange(type="ABSOLUTE", start=day, end=day), day)
    offset = TimeOffset(name="yoy", unit="YEAR", value=-1)
    window = resolve_time_range(TimeRange(type="RELATIVE", unit="DAY", value=1), day)
    assert window and shift_window(window, offset)[0].date() == date(2023, 2, 28)
    assert resolve_time_range(TimeRange(type="ALL"), day) is None
    assert resolve_time_range(TimeRange(type="ALL"), date(2026, 1, 1)) is None
