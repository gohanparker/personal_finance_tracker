from __future__ import annotations

from datetime import date, timedelta

# Rolling windows ending today (inclusive) and completed previous calendar
# periods, shared by the desktop dashboard.
DATE_PRESETS: dict[str, tuple[str, int | None]] = {
    "last_week": ("Last week", 7),
    "last_month": ("Last month", 30),
    "last_quarter": ("Last quarter", 90),
    "last_year": ("Last year", 365),
    "last_calendar_month": ("Last calendar month", None),
    "last_calendar_year": ("Last calendar year", None),
}


def preset_range(key: str, today: date | None = None) -> tuple[date, date]:
    if key not in DATE_PRESETS:
        raise ValueError(f"Unknown date preset: {key}")
    end_day = today if today is not None else date.today()
    if key == "last_calendar_month":
        end = end_day.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    if key == "last_calendar_year":
        year = end_day.year - 1
        return date(year, 1, 1), date(year, 12, 31)
    days = DATE_PRESETS[key][1]
    if days is None:
        raise ValueError(f"Unknown date preset: {key}")
    start = end_day - timedelta(days=days - 1)
    return start, end_day
