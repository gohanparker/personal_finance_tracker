from __future__ import annotations

from datetime import date, timedelta

# Rolling windows ending today (inclusive), shared by the desktop dashboard and
# mirrored by the Android app's DateFilters.
DATE_PRESETS: dict[str, tuple[str, int]] = {
    "last_week": ("Last week", 7),
    "last_month": ("Last month", 30),
    "last_quarter": ("Last quarter", 90),
}


def preset_range(key: str, today: date | None = None) -> tuple[date, date]:
    if key not in DATE_PRESETS:
        raise ValueError(f"Unknown date preset: {key}")
    days = DATE_PRESETS[key][1]
    end = today if today is not None else date.today()
    start = end - timedelta(days=days - 1)
    return start, end
