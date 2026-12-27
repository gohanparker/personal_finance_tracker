package com.personalfinance.tracker.core

import java.time.LocalDate
import kotlin.math.round

data class MonthlyPoint(
    val month: String,
    val label: String,
    val income: Double,
    val expenses: Double,
    val net: Double,
    val count: Int,
)

data class CategorySpend(
    val categoryId: String,
    val amount: Double,
    val count: Int,
    val share: Double,
)

data class DashboardData(
    val currency: String,
    val account: String?,
    val accounts: List<String>,
    val currencies: List<String>,
    val income: Double,
    val expenses: Double,
    val net: Double,
    val transactionCount: Int,
    val monthly: List<MonthlyPoint>,
    val categories: List<CategorySpend>,
    val recent: List<Transaction>,
)

object DashboardCalculator {
    private const val MAX_MONTHS = 12
    private const val MAX_CATEGORIES = 10
    private const val MAX_RECENT = 50
    private val MONTH_LABELS = listOf(
        "Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    )

    fun compute(
        allTransactions: List<Transaction>,
        preferredCurrency: String,
        preferredAccount: String?,
        defaultCurrency: String,
        extraAccounts: List<String> = emptyList(),
        extraCurrencies: List<String> = emptyList(),
        dateFrom: LocalDate? = null,
        dateTo: LocalDate? = null,
    ): DashboardData {
        val fallbackCurrency = defaultCurrency.ifBlank { "AUD" }
        val currencies = (allTransactions.map { it.currency } + extraCurrencies + fallbackCurrency)
            .filter { it.isNotBlank() }
            .distinct()
            .sorted()
        val currency = when {
            preferredCurrency.isNotBlank() -> preferredCurrency
            currencies.contains(fallbackCurrency) -> fallbackCurrency
            currencies.isNotEmpty() -> currencies.first()
            else -> fallbackCurrency
        }
        val currencyOptions = (currencies + currency).distinct().sorted()

        val accounts = (allTransactions.map { it.accountId } + extraAccounts)
            .filter { it.isNotBlank() }
            .distinct()
            .sorted()
        val account = preferredAccount?.takeIf { it.isNotBlank() && accounts.contains(it) }

        val dateWindow = DateFilters.window(dateFrom, dateTo)
        val filtered = allTransactions.filter {
            it.currency == currency &&
                (account == null || it.accountId == account) &&
                DateFilters.matches(it.date, dateWindow)
        }

        var incomeRaw = 0.0
        var expensesRaw = 0.0
        val incomeByMonth = HashMap<String, Double>()
        val expenseByMonth = HashMap<String, Double>()
        val countByMonth = HashMap<String, Int>()
        val expenseByCategory = HashMap<String, Double>()
        val countByCategory = HashMap<String, Int>()

        for (tx in filtered) {
            when (tx.transactionType) {
                "income" -> incomeRaw += tx.amount
                "expense" -> expensesRaw += tx.amount
            }
            val month = tx.date.take(7)
            if (monthLabel(month) != month) {
                countByMonth[month] = (countByMonth[month] ?: 0) + 1
                if (tx.isIncome) incomeByMonth[month] = (incomeByMonth[month] ?: 0.0) + tx.amount
                if (tx.isExpense) expenseByMonth[month] = (expenseByMonth[month] ?: 0.0) + tx.amount
            }
            if (tx.isExpense) {
                val category = tx.categoryId.ifBlank { "uncategorized" }
                expenseByCategory[category] = (expenseByCategory[category] ?: 0.0) + tx.amount
                countByCategory[category] = (countByCategory[category] ?: 0) + 1
            }
        }

        val monthly = countByMonth.keys.sorted().takeLast(MAX_MONTHS).map { month ->
            val monthIncome = incomeByMonth[month] ?: 0.0
            val monthExpenses = expenseByMonth[month] ?: 0.0
            MonthlyPoint(
                month = month,
                label = monthLabel(month),
                income = round2(monthIncome),
                expenses = round2(monthExpenses),
                net = round2(monthIncome - monthExpenses),
                count = countByMonth[month] ?: 0,
            )
        }

        val categories = expenseByCategory.entries
            .sortedWith(compareByDescending<Map.Entry<String, Double>> { it.value }.thenBy { it.key })
            .take(MAX_CATEGORIES)
            .map { entry ->
                CategorySpend(
                    categoryId = entry.key,
                    amount = round2(entry.value),
                    count = countByCategory[entry.key] ?: 0,
                    share = if (expensesRaw > 0.0) entry.value / expensesRaw else 0.0,
                )
            }

        val recent = filtered
            .sortedWith(
                compareByDescending<Transaction> { it.date }
                    .thenByDescending { it.sortTimestamp }
                    .thenByDescending { it.pending }
                    .thenBy { it.transactionId },
            )
            .take(MAX_RECENT)

        return DashboardData(
            currency = currency,
            account = account,
            accounts = accounts,
            currencies = currencyOptions,
            income = round2(incomeRaw),
            expenses = round2(expensesRaw),
            net = round2(incomeRaw - expensesRaw),
            transactionCount = filtered.size,
            monthly = monthly,
            categories = categories,
            recent = recent,
        )
    }

    fun monthLabel(month: String): String {
        val index = month.drop(5).take(2).toIntOrNull()
        return if (index != null && index in 1..12) MONTH_LABELS[index - 1] else month
    }

    private fun round2(value: Double): Double = round(value * 100.0) / 100.0
}
