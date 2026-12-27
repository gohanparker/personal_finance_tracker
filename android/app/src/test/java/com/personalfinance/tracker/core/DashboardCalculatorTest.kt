package com.personalfinance.tracker.core

import java.time.LocalDate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DashboardCalculatorTest {
    private fun tx(
        id: String,
        date: String,
        amount: Double,
        type: String,
        currency: String = "AUD",
        account: String = "everyday",
        category: String = "uncategorized",
        pending: Boolean = false,
        sortTimestamp: String = "",
        description: String = id,
    ): Transaction = Transaction(
        transactionId = id,
        accountId = account,
        date = date,
        description = description,
        categoryId = category,
        transactionType = type,
        amount = amount,
        currency = currency,
        pending = pending,
        sortTimestamp = sortTimestamp,
    )

    @Test
    fun totalsRespectCurrencyAndAccountFilters() {
        val transactions = listOf(
            tx("1", "2026-08-01", 2500.0, "income", category = "salary"),
            tx("2", "2026-08-02", 12.5, "expense", category = "groceries"),
            tx("3", "2026-08-03", 7.5, "expense", category = "dining", account = "amex_platinum"),
            tx("4", "2026-08-04", 100.0, "expense", currency = "USD", category = "shopping"),
        )

        val all = DashboardCalculator.compute(
            allTransactions = transactions,
            preferredCurrency = "AUD",
            preferredAccount = null,
            defaultCurrency = "AUD",
            extraAccounts = listOf("savings"),
            extraCurrencies = listOf("EUR"),
        )

        assertEquals("AUD", all.currency)
        assertEquals(2500.0, all.income, 0.001)
        assertEquals(20.0, all.expenses, 0.001)
        assertEquals(2480.0, all.net, 0.001)
        assertEquals(3, all.transactionCount)
        assertEquals(listOf("amex_platinum", "everyday", "savings"), all.accounts)
        assertEquals(listOf("AUD", "EUR", "USD"), all.currencies)
        assertNull(all.account)

        val amex = DashboardCalculator.compute(
            allTransactions = transactions,
            preferredCurrency = "AUD",
            preferredAccount = "amex_platinum",
            defaultCurrency = "AUD",
        )
        assertEquals("amex_platinum", amex.account)
        assertEquals(0.0, amex.income, 0.001)
        assertEquals(7.5, amex.expenses, 0.001)
        assertEquals(-7.5, amex.net, 0.001)
        assertEquals(1, amex.transactionCount)
        assertEquals(listOf("3"), amex.recent.map { it.transactionId })

        val usd = DashboardCalculator.compute(
            allTransactions = transactions,
            preferredCurrency = "USD",
            preferredAccount = null,
            defaultCurrency = "AUD",
            extraCurrencies = listOf("EUR"),
        )
        assertEquals("USD", usd.currency)
        assertEquals(100.0, usd.expenses, 0.001)
        assertEquals(1, usd.transactionCount)
        assertEquals(listOf("USD", "AUD", "EUR").toSet(), usd.currencies.toSet())
    }

    @Test
    fun invalidPreferredAccountAndCurrencyFallBackSafely() {
        val transactions = listOf(
            tx("1", "2026-08-01", 10.0, "expense", currency = "USD", account = "everyday"),
        )

        val result = DashboardCalculator.compute(
            allTransactions = transactions,
            preferredCurrency = "",
            preferredAccount = "closed_account",
            defaultCurrency = "AUD",
            extraAccounts = listOf("savings"),
        )

        assertEquals("AUD", result.currency)
        assertEquals(listOf("AUD", "USD"), result.currencies)
        assertNull(result.account)
        assertEquals(0.0, result.expenses, 0.001)
        assertEquals(0, result.transactionCount)
        assertEquals(listOf("everyday", "savings"), result.accounts)
    }

    @Test
    fun monthlySeriesKeepsLastTwelveMonthsSortedAscending() {
        val start = java.time.YearMonth.of(2025, 1)
        val transactions = (0..13).map { offset ->
            val month = start.plusMonths(offset.toLong())
            tx(
                id = "m$offset",
                date = "${month}-15",
                amount = 100.0 * (offset + 1),
                type = "income",
            )
        } + listOf(
            tx("e1", "2026-02-10", 40.0, "expense"),
            tx("e2", "2026-02-20", 10.0, "expense"),
            tx("bad", "not-a-date", 99.0, "expense"),
        )

        val result = DashboardCalculator.compute(
            allTransactions = transactions,
            preferredCurrency = "AUD",
            preferredAccount = null,
            defaultCurrency = "AUD",
        )

        assertEquals(12, result.monthly.size)
        assertEquals("2025-03", result.monthly.first().month)
        assertEquals("Mar", result.monthly.first().label)
        assertEquals("2026-02", result.monthly.last().month)
        assertEquals("Feb", result.monthly.last().label)
        // 2026-02 has income 1400 (the 14th month) and expenses 40 + 10.
        val feb = result.monthly.last()
        assertEquals(1400.0, feb.income, 0.001)
        assertEquals(50.0, feb.expenses, 0.001)
        assertEquals(1350.0, feb.net, 0.001)
        assertEquals(3, feb.count)
        // The 2025-01 and 2025-02 income rows fall outside the last twelve months.
        assertFalse(result.monthly.any { it.month == "2025-02" })
        // Totals include every transaction, including the row with the malformed date.
        assertEquals(10500.0, result.income, 0.001)
        assertEquals(149.0, result.expenses, 0.001)
        assertEquals(17, result.transactionCount)
    }

    @Test
    fun categoriesAreRankedLimitedAndSharesUseTotalExpenses() {
        val base = listOf(
            tx("g1", "2026-08-01", 30.0, "expense", category = "groceries"),
            tx("g2", "2026-08-02", 10.0, "expense", category = "groceries"),
            tx("d1", "2026-08-03", 25.0, "expense", category = "dining"),
            tx("u1", "2026-08-04", 15.0, "expense", category = " "),
            tx("x1", "2026-08-05", 20.0, "expense", category = "dining"),
            tx("inc", "2026-08-06", 1000.0, "income", category = "salary"),
            tx("usd", "2026-08-07", 500.0, "expense", currency = "USD", category = "travel"),
        ) + (1..12).map { index ->
            tx("c$index", "2026-08-08", 1.0, "expense", category = "other_$index")
        }

        val result = DashboardCalculator.compute(
            allTransactions = base,
            preferredCurrency = "AUD",
            preferredAccount = null,
            defaultCurrency = "AUD",
        )

        assertEquals(10, result.categories.size)
        assertEquals("dining", result.categories[0].categoryId)
        assertEquals(45.0, result.categories[0].amount, 0.001)
        assertEquals(2, result.categories[0].count)
        assertEquals("groceries", result.categories[1].categoryId)
        assertEquals(40.0, result.categories[1].amount, 0.001)
        assertEquals("uncategorized", result.categories[2].categoryId)
        assertEquals(15.0, result.categories[2].amount, 0.001)

        val totalExpenses = 45.0 + 40.0 + 15.0 + 12.0
        assertEquals(45.0 / totalExpenses, result.categories[0].share, 0.0001)
        // Shares use all expenses as the denominator; only the top ten categories are shown.
        assertEquals((45.0 + 40.0 + 15.0 + 7.0) / totalExpenses, result.categories.sumOf { it.share }, 0.0001)
        // 12 one-dollar categories tie; sorted by id and trimmed at 10.
        assertEquals(result.categories.drop(3).map { it.categoryId }.sorted(), result.categories.drop(3).map { it.categoryId })
        assertFalse(result.categories.any { it.categoryId == "travel" })
        assertFalse(result.categories.any { it.categoryId == "salary" })
    }

    @Test
    fun recentTransactionsSortByDateTimestampAndPendingAndLimitFifty() {
        val transactions = (1..55).map { index ->
            tx(
                id = "t${index.toString().padStart(2, '0')}",
                date = "2026-08-${(index % 28 + 1).toString().padStart(2, '0')}",
                amount = index.toDouble(),
                type = "expense",
            )
        } + listOf(
            tx("same-old", "2026-09-01", 1.0, "expense", sortTimestamp = "2026-09-01T10:00:00Z"),
            tx("same-new", "2026-09-01", 1.0, "expense", sortTimestamp = "2026-09-01T11:00:00Z"),
            tx(
                "pending",
                "2026-09-01",
                5.0,
                "expense",
                pending = true,
                sortTimestamp = "2026-09-01T10:00:00Z",
            ),
        )

        val result = DashboardCalculator.compute(
            allTransactions = transactions,
            preferredCurrency = "AUD",
            preferredAccount = null,
            defaultCurrency = "AUD",
        )

        assertEquals(50, result.recent.size)
        assertEquals("same-new", result.recent[0].transactionId)
        assertEquals("pending", result.recent[1].transactionId)
        assertTrue(result.recent[1].pending)
        assertEquals("same-old", result.recent[2].transactionId)
        // Fifty newest rows are kept: 3 September rows plus 47 of the 55 August rows.
        assertEquals("2026-08-05", result.recent.last().date)
        assertEquals("t04", result.recent.last().transactionId)
        // Pending rows are included in totals and counts.
        assertEquals(58, result.transactionCount)
    }

    @Test
    fun dateRangeFiltersTotalsMonthlyCategoriesAndRecentInclusively() {
        val transactions = listOf(
            tx("old", "2026-11-01", 1000.0, "income", category = "salary"),
            tx("edge-start", "2026-12-01", 50.0, "expense", category = "groceries"),
            tx("middle", "2026-12-10", 20.0, "expense", category = "dining", account = "amex_platinum"),
            tx("edge-end", "2026-12-21", 100.0, "income", category = "salary"),
            tx("new", "2026-12-27", 30.0, "expense", category = "dining"),
            tx("bad", "not-a-date", 999.0, "expense", category = "dining"),
            tx("usd", "2026-12-10", 500.0, "expense", currency = "USD", category = "travel"),
        )

        val result = DashboardCalculator.compute(
            allTransactions = transactions,
            preferredCurrency = "AUD",
            preferredAccount = null,
            defaultCurrency = "AUD",
            dateFrom = LocalDate.of(2026, 12, 1),
            dateTo = LocalDate.of(2026, 12, 21),
        )

        assertEquals(100.0, result.income, 0.001)
        assertEquals(70.0, result.expenses, 0.001)
        assertEquals(30.0, result.net, 0.001)
        assertEquals(3, result.transactionCount)
        assertEquals(listOf("2026-12"), result.monthly.map { it.month })
        assertEquals(100.0, result.monthly.first().income, 0.001)
        assertEquals(70.0, result.monthly.first().expenses, 0.001)
        assertEquals(3, result.monthly.first().count)
        assertEquals(listOf("groceries", "dining"), result.categories.map { it.categoryId })
        assertEquals(50.0, result.categories[0].amount, 0.001)
        assertEquals(20.0, result.categories[1].amount, 0.001)
        assertEquals(50.0 / 70.0, result.categories[0].share, 0.0001)
        assertEquals(listOf("edge-end", "middle", "edge-start"), result.recent.map { it.transactionId })
        // Currency and account option lists stay global while a date range is active.
        assertEquals(listOf("AUD", "USD"), result.currencies)
        assertEquals(listOf("amex_platinum", "everyday"), result.accounts)

        // Reversed bounds are normalized to the same inclusive window.
        val swapped = DashboardCalculator.compute(
            allTransactions = transactions,
            preferredCurrency = "AUD",
            preferredAccount = null,
            defaultCurrency = "AUD",
            dateFrom = LocalDate.of(2026, 12, 21),
            dateTo = LocalDate.of(2026, 12, 1),
        )
        assertEquals(result.transactionCount, swapped.transactionCount)
        assertEquals(result.expenses, swapped.expenses, 0.001)
        assertEquals(result.recent.map { it.transactionId }, swapped.recent.map { it.transactionId })

        val empty = DashboardCalculator.compute(
            allTransactions = transactions,
            preferredCurrency = "AUD",
            preferredAccount = null,
            defaultCurrency = "AUD",
            dateFrom = LocalDate.of(2027, 1, 1),
            dateTo = LocalDate.of(2027, 1, 31),
        )
        assertEquals(0, empty.transactionCount)
        assertEquals(0.0, empty.income, 0.001)
        assertEquals(0.0, empty.expenses, 0.001)
        assertTrue(empty.monthly.isEmpty())
        assertTrue(empty.categories.isEmpty())
        assertTrue(empty.recent.isEmpty())
    }

    @Test
    fun monthLabelHandlesValidAndUnknownMonths() {
        assertEquals("Jan", DashboardCalculator.monthLabel("2026-01"))
        assertEquals("Dec", DashboardCalculator.monthLabel("2026-12"))
        assertEquals("2026-13", DashboardCalculator.monthLabel("2026-13"))
        assertEquals("nope", DashboardCalculator.monthLabel("nope"))
    }
}
