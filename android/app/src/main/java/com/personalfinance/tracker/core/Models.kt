package com.personalfinance.tracker.core

data class Transaction(
    val transactionId: String,
    val accountId: String,
    val date: String,
    val description: String,
    val counterparty: String? = null,
    val categoryId: String = "uncategorized",
    val transactionType: String,
    val amount: Double,
    val currency: String,
    val sourceSystem: String = "",
    val loadedAt: String? = null,
    val pending: Boolean = false,
    val pendingState: String? = null,
    val pendingError: String? = null,
    val sortTimestamp: String = loadedAt ?: "",
) {
    val isIncome: Boolean get() = transactionType == "income"
    val isExpense: Boolean get() = transactionType == "expense"

    val signedAmount: Double
        get() = when (transactionType) {
            "income" -> amount
            "expense" -> -amount
            else -> 0.0
        }
}

data class ImportRecord(
    val fileName: String,
    val status: String,
    val transactionCount: Int,
    val errorMessage: String?,
    val syncedAt: String?,
)

data class Snapshot(
    val serverTime: String,
    val householdId: String,
    val defaultCurrency: String,
    val accounts: List<String>,
    val currencies: List<String>,
    val transactions: List<Transaction>,
    val imports: List<ImportRecord>,
)
