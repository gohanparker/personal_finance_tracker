package com.personalfinance.tracker.core

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.time.LocalDate
import java.util.Locale

class FormatAndValidationTest {
    private lateinit var originalLocale: Locale

    @Before
    fun setUp() {
        originalLocale = Locale.getDefault()
        Locale.setDefault(Locale.US)
    }

    @After
    fun tearDown() {
        Locale.setDefault(originalLocale)
    }

    @Test
    fun slugifyMatchesDesktopRules() {
        assertEquals("amex_platinum", Validation.slugifyAccount(" Amex  Platinum "))
        assertEquals("everyday", Validation.slugifyAccount("Everyday"))
        assertEquals("a_b_c", Validation.slugifyAccount("A---B___C"))
        assertEquals("", Validation.slugifyAccount("!!!"))
        assertEquals("", Validation.slugifyAccount("   "))
        assertEquals(40, Validation.slugifyAccount("a".repeat(60)).length)
        assertEquals(60, Validation.slugifyCategory("b".repeat(80)).length)
        assertEquals("bonus_pay", Validation.slugifyCategory("  Bonus Pay "))
    }

    @Test
    fun parseAmountAcceptsPositiveAmountsUpToTwoDecimals() {
        assertEquals(12.5, Validation.parseAmount("12.50")!!, 0.0001)
        assertEquals(12.5, Validation.parseAmount("12,50")!!, 0.0001)
        assertEquals(12.5, Validation.parseAmount(" 12.5 ")!!, 0.0001)
        assertEquals(0.01, Validation.parseAmount("0.01")!!, 0.0001)
        assertEquals(1_000_000_000.0, Validation.parseAmount("1000000000")!!, 0.0001)

        assertNull(Validation.parseAmount(""))
        assertNull(Validation.parseAmount("abc"))
        assertNull(Validation.parseAmount("-5"))
        assertNull(Validation.parseAmount("0"))
        assertNull(Validation.parseAmount("0.00"))
        assertNull(Validation.parseAmount("0.001"))
        assertNull(Validation.parseAmount("1.234"))
        assertNull(Validation.parseAmount("9.995"))
        assertNull(Validation.parseAmount("1000000000.01"))
        assertNull(Validation.parseAmount("1000000001"))
        assertNull(Validation.parseAmount("1e5"))
        assertNull(Validation.parseAmount("1,234.56"))
    }

    @Test
    fun usernameAndPinValidationMatchDesktopRules() {
        assertEquals("alex.smith", Validation.normalizeUsername("  Alex.Smith "))
        assertEquals("alex_1", Validation.normalizeUsername("ALEX_1"))
        assertTrue(Validation.isValidUsername("alex"))
        assertTrue(Validation.isValidUsername("  Alex.Smith "))
        assertTrue(Validation.isValidUsername("a_b-c.1"))
        assertTrue(Validation.isValidUsername("123"))
        assertEquals(32, Validation.normalizeUsername("a".repeat(32)).length)
        assertTrue(Validation.isValidUsername("a".repeat(32)))

        assertFalse(Validation.isValidUsername(""))
        assertFalse(Validation.isValidUsername("   "))
        assertFalse(Validation.isValidUsername("ab"))
        assertFalse(Validation.isValidUsername("a".repeat(33)))
        assertFalse(Validation.isValidUsername("bad name"))
        assertFalse(Validation.isValidUsername("bad@name"))
        assertFalse(Validation.isValidUsername("-alex"))
        assertFalse(Validation.isValidUsername(".alex"))

        assertTrue(Validation.isValidPin("2468"))
        assertTrue(Validation.isValidPin(" 0000 "))
        assertTrue(Validation.isValidPin("123456789012"))
        assertFalse(Validation.isValidPin(""))
        assertFalse(Validation.isValidPin("123"))
        assertFalse(Validation.isValidPin("1234567890123"))
        assertFalse(Validation.isValidPin("12ab"))
        assertFalse(Validation.isValidPin("12 34"))
    }

    @Test
    fun normalizeServerUrlAddsSchemeAndRejectsInvalidUrls() {
        assertEquals("http://100.64.0.10:8502", Validation.normalizeServerUrl("100.64.0.10:8502"))
        assertEquals("http://192.168.1.20:8502", Validation.normalizeServerUrl(" http://192.168.1.20:8502/ "))
        assertEquals("https://finance.tailnet.ts.net", Validation.normalizeServerUrl("https://finance.tailnet.ts.net"))
        assertEquals("http://localhost:8502", Validation.normalizeServerUrl("localhost:8502"))

        assertNull(Validation.normalizeServerUrl(""))
        assertNull(Validation.normalizeServerUrl("   "))
        assertNull(Validation.normalizeServerUrl("ftp://100.64.0.10:8502"))
        assertNull(Validation.normalizeServerUrl("http://"))
        assertNull(Validation.normalizeServerUrl("http://exa mple.com"))
    }

    @Test
    fun uploadNameChecksAndSanitizing() {
        assertTrue(Validation.isSupportedStatementName("statement.csv"))
        assertTrue(Validation.isSupportedStatementName("Statement.PDF"))
        assertFalse(Validation.isSupportedStatementName("statement.txt"))
        assertFalse(Validation.isSupportedStatementName("csv"))

        assertEquals("My_Statement.csv", Validation.sanitizeUploadName("../../My Statement.CSV"))
        assertEquals("statement.csv", Validation.sanitizeUploadName("statement.csv"))
        assertEquals("amex-2026_1.pdf", Validation.sanitizeUploadName("amex-2026 (1).pdf"))
        assertEquals("statement", Validation.sanitizeUploadName("statement."))
        assertEquals("statement.csv", Validation.sanitizeUploadName("statement.csv."))
        assertEquals("a.csv", Validation.sanitizeUploadName("a.csv"))
        assertEquals("x".repeat(90) + ".csv", Validation.sanitizeUploadName("x".repeat(120) + ".csv"))
        assertEquals("statement", Validation.sanitizeUploadName(""))
    }

    @Test
    fun byteFormattingAndRelativeTime() {
        assertEquals("0 B", Validation.formatBytes(0))
        assertEquals("1023 B", Validation.formatBytes(1023))
        assertEquals("1.0 KB", Validation.formatBytes(1024))
        assertEquals("1.5 MB", Validation.formatBytes(1572864))

        val now = 1_000_000_000L
        assertEquals("never", Validation.relativeTime(0L, now))
        assertEquals("just now", Validation.relativeTime(now - 1_000L, now))
        assertEquals("just now", Validation.relativeTime(now + 1_000L, now))
        assertEquals("45s ago", Validation.relativeTime(now - 45_000L, now))
        assertEquals("2m ago", Validation.relativeTime(now - 120_000L, now))
        assertEquals("2h ago", Validation.relativeTime(now - 7_200_000L, now))
        assertEquals("2d ago", Validation.relativeTime(now - 172_800_000L, now))
    }

    @Test
    fun moneyFormattingUsesCurrencySymbolAndSigns() {
        assertEquals("$12.50", MoneyFormat.format(12.5, "USD"))
        assertEquals("$1,234.56", MoneyFormat.format(1234.56, "USD"))
        assertEquals("+$12.50", MoneyFormat.formatSigned(12.5, "USD"))
        assertEquals("\u2212$12.50", MoneyFormat.formatSigned(-12.5, "USD"))
        assertEquals("$0.00", MoneyFormat.formatSigned(0.0, "USD"))
    }

    @Test
    fun labelsAndDateFormatting() {
        assertEquals("Amex Platinum", Labels.account("amex_platinum"))
        assertEquals("Everyday", Labels.account("everyday"))
        assertEquals("", Labels.account(""))
        assertEquals("5 Aug 2026", DateLabels.format("2026-08-05"))
        assertEquals("31 Dec 2026", DateLabels.format("2026-12-31"))
        assertEquals("not-a-date", DateLabels.format("not-a-date"))
        assertEquals(
            "21 Dec 2026 – 27 Dec 2026",
            DateLabels.range(DateWindow(LocalDate.of(2026, 12, 21), LocalDate.of(2026, 12, 27))),
        )
        assertEquals(
            "27 Dec 2026",
            DateLabels.range(DateWindow(LocalDate.of(2026, 12, 27), LocalDate.of(2026, 12, 27))),
        )
        assertEquals("Dining out", DateLabels.categoryLabel("dining_out"))
        assertEquals("Groceries", DateLabels.categoryLabel("groceries"))
    }

    @Test
    fun isoDateValidation() {
        assertTrue(Validation.isValidIsoDate("2026-08-05"))
        assertTrue(Validation.isValidIsoDate("2024-02-29"))
        assertFalse(Validation.isValidIsoDate("2025-02-29"))
        assertFalse(Validation.isValidIsoDate("05/08/2026"))
        assertFalse(Validation.isValidIsoDate(""))
        assertFalse(Validation.isValidIsoDate("2026-8-5"))
    }
}
