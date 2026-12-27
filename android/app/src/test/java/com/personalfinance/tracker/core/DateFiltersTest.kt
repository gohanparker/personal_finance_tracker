package com.personalfinance.tracker.core

import java.time.LocalDate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DateFiltersTest {
    private val today = LocalDate.of(2026, 12, 27)

    @Test
    fun presetsAreRollingWindowsEndingTodayInclusive() {
        assertEquals(
            DateWindow(LocalDate.of(2026, 12, 21), today),
            DateFilters.resolve(DateFilter.Preset(DateRangePreset.LAST_WEEK), today),
        )
        assertEquals(
            DateWindow(LocalDate.of(2026, 11, 28), today),
            DateFilters.resolve(DateFilter.Preset(DateRangePreset.LAST_MONTH), today),
        )
        assertEquals(
            DateWindow(LocalDate.of(2026, 9, 29), today),
            DateFilters.resolve(DateFilter.Preset(DateRangePreset.LAST_QUARTER), today),
        )
        assertEquals(
            listOf("Last week", "Last month", "Last quarter"),
            DateRangePreset.entries.map { it.label },
        )
        assertNull(DateFilters.resolve(DateFilter.All, today))
    }

    @Test
    fun customRangeSwapsReversedBoundsAndFiltersInclusively() {
        val resolved = DateFilters.resolve(
            DateFilter.Custom(LocalDate.of(2026, 12, 27), LocalDate.of(2026, 12, 21)),
            today,
        )
        assertEquals(DateWindow(LocalDate.of(2026, 12, 21), LocalDate.of(2026, 12, 27)), resolved)
        assertTrue(DateFilters.matches("2026-12-21", resolved))
        assertTrue(DateFilters.matches("2026-12-27", resolved))
        assertFalse(DateFilters.matches("2026-12-20", resolved))
        assertFalse(DateFilters.matches("2026-12-28", resolved))
    }

    @Test
    fun malformedDatesAreExcludedOnlyWhileFilterIsActive() {
        val window = DateWindow(LocalDate.of(2026, 12, 21), LocalDate.of(2026, 12, 27))
        assertFalse(DateFilters.matches("not-a-date", window))
        assertFalse(DateFilters.matches("", window))
        assertTrue(DateFilters.matches("not-a-date", null))
        assertTrue(DateFilters.matches("1999-01-01", null))
    }

    @Test
    fun windowHelperBuildsOpenEndedAndNormalizedWindows() {
        assertNull(DateFilters.window(null, null))
        assertEquals(
            DateWindow(LocalDate.of(2026, 12, 21), LocalDate.MAX),
            DateFilters.window(LocalDate.of(2026, 12, 21), null),
        )
        assertEquals(
            DateWindow(LocalDate.MIN, LocalDate.of(2026, 12, 27)),
            DateFilters.window(null, LocalDate.of(2026, 12, 27)),
        )
        assertEquals(
            DateWindow(LocalDate.of(2026, 12, 21), LocalDate.of(2026, 12, 27)),
            DateFilters.window(LocalDate.of(2026, 12, 27), LocalDate.of(2026, 12, 21)),
        )
    }

    @Test
    fun utcMillisRoundTripDateOnlyValues() {
        val date = LocalDate.of(2026, 12, 27)
        val millis = DateFilters.toUtcMillis(date)
        assertEquals(1_798_329_600_000L, millis)
        assertEquals(date, DateFilters.fromUtcMillis(millis))
        assertEquals(LocalDate.of(2024, 2, 29), DateFilters.fromUtcMillis(DateFilters.toUtcMillis(LocalDate.of(2024, 2, 29))))
    }
}
