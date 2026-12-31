package com.personalfinance.tracker.data.network

import com.personalfinance.tracker.core.ImportRecord
import com.personalfinance.tracker.core.Snapshot
import com.personalfinance.tracker.core.Transaction
import org.json.JSONArray
import org.json.JSONObject
import org.json.JSONException
import java.time.Instant
import java.time.OffsetDateTime
import java.util.Locale

data class LoginResult(
    val token: String,
    val expiresAt: Long,
    val householdId: String,
    val defaultCurrency: String,
    val serverTime: String,
    val username: String,
    val userId: String,
)

object SnapshotParser {
    private const val DEFAULT_TOKEN_LIFETIME_MILLIS = 29L * 24 * 3600 * 1000

    fun parseLogin(body: String): LoginResult {
        val json = JSONObject(body)
        val token = json.optString("token", "")
        if (token.isBlank()) throw JSONException("Login response is missing a token")
        return LoginResult(
            token = token,
            expiresAt = parseExpiry(json.optString("expires_at", "")),
            householdId = json.optNullableString("household_id") ?: "home",
            defaultCurrency = json.optNullableString("default_currency") ?: "",
            serverTime = json.optNullableString("server_time") ?: "",
            username = json.optNullableString("username") ?: "",
            userId = json.optNullableString("user_id") ?: "",
        )
    }

    fun parseSnapshot(body: String): Snapshot {
        val json = JSONObject(body)
        val transactions = json.optJSONArray("transactions")?.let { array ->
            buildList {
                for (index in 0 until array.length()) {
                    val obj = array.optJSONObject(index) ?: continue
                    val id = obj.optNullableString("transaction_id") ?: continue
                    val amount = obj.optDouble("amount", Double.NaN)
                    add(
                        Transaction(
                            transactionId = id,
                            accountId = obj.optNullableString("account_id") ?: "",
                            date = obj.optNullableString("transaction_date") ?: "",
                            description = obj.optNullableString("description") ?: "",
                            counterparty = obj.optNullableString("counterparty"),
                            categoryId = obj.optNullableString("category_id") ?: "uncategorized",
                            transactionType = obj.optNullableString("transaction_type") ?: "expense",
                            amount = if (amount.isFinite()) amount else 0.0,
                            currency = obj.optNullableString("currency") ?: "AUD",
                            sourceSystem = obj.optNullableString("source_system") ?: "",
                            loadedAt = obj.optNullableString("loaded_at"),
                        ),
                    )
                }
            }
        } ?: emptyList()

        val imports = json.optJSONArray("imports")?.let { array ->
            buildList {
                for (index in 0 until array.length()) {
                    val obj = array.optJSONObject(index) ?: continue
                    val fileName = obj.optNullableString("file_name") ?: continue
                    add(
                        ImportRecord(
                            fileName = fileName,
                            status = obj.optNullableString("status") ?: "unknown",
                            transactionCount = obj.optInt("transaction_count", 0),
                            errorMessage = obj.optNullableString("error_message"),
                            syncedAt = obj.optNullableString("synced_at"),
                        ),
                    )
                }
            }
        } ?: emptyList()

        return Snapshot(
            serverTime = json.optNullableString("server_time") ?: "",
            householdId = json.optNullableString("household_id") ?: "home",
            defaultCurrency = json.optNullableString("default_currency") ?: "AUD",
            accounts = json.optJSONArray("accounts").toStringList(),
            currencies = json.optJSONArray("currencies").toStringList(),
            transactions = transactions,
            imports = imports,
        )
    }

    fun parseExpiry(iso: String): Long {
        if (iso.isBlank()) return System.currentTimeMillis() + DEFAULT_TOKEN_LIFETIME_MILLIS
        return try {
            OffsetDateTime.parse(iso).toInstant().toEpochMilli()
        } catch (exc: Exception) {
            try {
                Instant.parse(iso).toEpochMilli()
            } catch (exc2: Exception) {
                System.currentTimeMillis() + DEFAULT_TOKEN_LIFETIME_MILLIS
            }
        }
    }

    fun encodeStringList(values: List<String>): String {
        val array = JSONArray()
        values.forEach { array.put(it) }
        return array.toString()
    }

    fun decodeStringList(raw: String?): List<String> {
        if (raw.isNullOrBlank()) return emptyList()
        return try {
            JSONArray(raw).toStringList()
        } catch (exc: Exception) {
            emptyList()
        }
    }

    fun parseErrorCode(body: String): String? {
        return try {
            JSONObject(body).optNullableString("error")
        } catch (exc: Exception) {
            null
        }
    }

    private fun JSONArray?.toStringList(): List<String> {
        if (this == null) return emptyList()
        return buildList {
            for (index in 0 until length()) {
                val value = optString(index, "")
                if (value.isNotBlank()) add(value)
            }
        }
    }

    private fun JSONObject.optNullableString(name: String): String? {
        if (!has(name) || isNull(name)) return null
        return optString(name).takeIf { it.isNotBlank() }
    }
}

fun parseCurrencyCode(raw: String): String = raw.trim().uppercase(Locale.US)
