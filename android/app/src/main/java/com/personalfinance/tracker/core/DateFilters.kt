package com.personalfinance.tracker.core

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset

/**
 * Rolling quick ranges ending today (inclusive), mirroring scripts/date_presets.py
 * on the desktop dashboard.
 */
enum class DateRangePreset(val label: String, val days: Long) {
    LAST_WEEK("Last week", 7),
    LAST_MONTH("Last month", 30),
    LAST_QUARTER("Last quarter", 90),
}

data class DateWindow(val from: LocalDate, val to: LocalDate)

sealed interface DateFilter {
    data object All : DateFilter
    data class Preset(val preset: DateRangePreset) : DateFilter
    data class Custom(val from: LocalDate, val to: LocalDate) : DateFilter
}

object DateFilters {
    /** Returns the inclusive window for [filter], or null when all dates are shown. */
    fun resolve(filter: DateFilter, today: LocalDate): DateWindow? = when (filter) {
        DateFilter.All -> null
        is DateFilter.Preset -> DateWindow(
            from = today.minusDays(filter.preset.days - 1),
            to = today,
        )
        is DateFilter.Custom -> {
            val from = minOf(filter.from, filter.to)
            val to = maxOf(filter.from, filter.to)
            DateWindow(from = from, to = to)
        }
    }

    /** Builds an inclusive window from optional bounds, swapping reversed bounds. */
    fun window(from: LocalDate?, to: LocalDate?): DateWindow? {
        if (from == null && to == null) return null
        val start = from ?: LocalDate.MIN
        val end = to ?: LocalDate.MAX
        return if (start <= end) DateWindow(start, end) else DateWindow(end, start)
    }

    /**
     * Inclusive date check. With no active window every transaction matches; while a
     * window is active, rows with malformed dates are excluded.
     */
    fun matches(isoDate: String, window: DateWindow?): Boolean {
        if (window == null) return true
        val parsed = runCatching { LocalDate.parse(isoDate) }.getOrNull() ?: return false
        return !parsed.isBefore(window.from) && !parsed.isAfter(window.to)
    }

    /** Material3 date pickers use UTC midnight epoch millis for date-only values. */
    fun toUtcMillis(date: LocalDate): Long =
        date.atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli()

    fun fromUtcMillis(millis: Long): LocalDate =
        Instant.ofEpochMilli(millis).atZone(ZoneOffset.UTC).toLocalDate()
}
