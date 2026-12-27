package com.personalfinance.tracker.core

import java.math.BigDecimal
import java.math.RoundingMode
import java.net.URI
import java.time.LocalDate
import java.util.Locale
import kotlin.math.abs

object MoneyFormat {
    fun format(amount: Double, currency: String): String {
        return try {
            val code = currency.ifBlank { "AUD" }.uppercase(Locale.US)
            val formatter = java.text.NumberFormat.getCurrencyInstance(Locale.getDefault())
            formatter.currency = java.util.Currency.getInstance(code)
            formatter.minimumFractionDigits = 2
            formatter.maximumFractionDigits = 2
            formatter.format(amount)
        } catch (exc: Exception) {
            String.format(Locale.US, "%s %,.2f", currency.ifBlank { "AUD" }, amount)
        }
    }

    fun formatSigned(amount: Double, currency: String): String {
        val formatted = format(abs(amount), currency)
        return when {
            amount < 0 -> "−$formatted"
            amount > 0 -> "+$formatted"
            else -> formatted
        }
    }
}

object Validation {
    const val MAX_UPLOAD_BYTES = 25L * 1024 * 1024
    private val SLUG_RE = Regex("[^a-z0-9]+")
    private val AMOUNT_RE = Regex("^[0-9]{1,10}([.][0-9]{1,2})?$")
    private val MAX_AMOUNT = BigDecimal("1000000000")
    private val FILENAME_RE = Regex("[^A-Za-z0-9._-]+")
    private val USERNAME_RE = Regex("^[a-z0-9][a-z0-9._-]{2,31}$")
    private val PIN_RE = Regex("^[0-9]{4,12}$")

    fun normalizeUsername(raw: String): String = raw.trim().lowercase(Locale.US)

    fun isValidUsername(raw: String): Boolean = USERNAME_RE.matches(normalizeUsername(raw))

    fun isValidPin(raw: String): Boolean = PIN_RE.matches(raw.trim())

    fun slugifyAccount(raw: String): String =
        raw.trim().lowercase().replace(SLUG_RE, "_").trim('_').take(40).trim('_')

    fun slugifyCategory(raw: String): String =
        raw.trim().lowercase().replace(SLUG_RE, "_").trim('_').take(60).trim('_')

    fun parseAmount(raw: String): Double? {
        val text = raw.trim().replace(',', '.')
        if (!AMOUNT_RE.matches(text)) return null
        return try {
            val value = BigDecimal(text).setScale(2, RoundingMode.HALF_UP)
            if (value <= BigDecimal.ZERO || value > MAX_AMOUNT) null else value.toDouble()
        } catch (exc: NumberFormatException) {
            null
        }
    }

    fun isValidIsoDate(raw: String): Boolean =
        runCatching { LocalDate.parse(raw) }.isSuccess

    fun normalizeServerUrl(raw: String): String? {
        val trimmed = raw.trim()
        if (trimmed.isEmpty()) return null
        val lower = trimmed.lowercase(Locale.US)
        val withScheme = when {
            lower.startsWith("http://") || lower.startsWith("https://") -> trimmed
            trimmed.contains("://") -> return null
            else -> "http://$trimmed"
        }
        val value = withScheme.trimEnd('/')
        if (value.isEmpty()) return null
        return try {
            val uri = URI(value)
            val scheme = uri.scheme?.lowercase(Locale.US)
            if (scheme != "http" && scheme != "https") null
            else if (uri.host.isNullOrBlank()) null
            else value
        } catch (exc: Exception) {
            null
        }
    }

    fun isSupportedStatementName(name: String): Boolean {
        val lower = name.lowercase(Locale.US)
        return lower.endsWith(".csv") || lower.endsWith(".pdf")
    }

    fun sanitizeUploadName(rawName: String): String {
        val base = rawName.substringAfterLast('/').substringAfterLast('\\')
        val cleaned = base.replace(FILENAME_RE, "_").trim('.', '_')
        if (cleaned.isEmpty()) return "statement"
        val dot = cleaned.lastIndexOf('.')
        val suffix = if (dot >= 0) cleaned.substring(dot).lowercase(Locale.US) else ""
        val rawStem = if (dot >= 0) cleaned.substring(0, dot) else cleaned
        val stem = rawStem.trim('.', '_').ifEmpty { "statement" }.take(90)
        return stem + suffix
    }

    fun formatBytes(bytes: Long): String {
        if (bytes < 1024) return "$bytes B"
        val kb = bytes / 1024.0
        if (kb < 1024.0) return String.format(Locale.US, "%.1f KB", kb)
        return String.format(Locale.US, "%.1f MB", kb / 1024.0)
    }

    fun relativeTime(epochMillis: Long, nowMillis: Long): String {
        if (epochMillis <= 0L) return "never"
        val seconds = ((nowMillis - epochMillis).coerceAtLeast(0L)) / 1000
        return when {
            seconds < 10 -> "just now"
            seconds < 60 -> "${seconds}s ago"
            seconds < 3600 -> "${seconds / 60}m ago"
            seconds < 86400 -> "${seconds / 3600}h ago"
            else -> "${seconds / 86400}d ago"
        }
    }
}

object Labels {
    fun account(accountId: String): String =
        accountId.replace('_', ' ')
            .trim()
            .split(' ')
            .filter { it.isNotEmpty() }
            .joinToString(" ") { word -> word.replaceFirstChar { it.uppercase() } }
            .ifEmpty { accountId }
}

object DateLabels {
    private val MONTHS = listOf(
        "Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    )

    fun format(isoDate: String): String {
        return try {
            format(LocalDate.parse(isoDate))
        } catch (exc: Exception) {
            isoDate
        }
    }

    fun format(date: LocalDate): String =
        "${date.dayOfMonth} ${MONTHS[date.monthValue - 1]} ${date.year}"

    fun range(window: DateWindow): String {
        val from = format(window.from)
        val to = format(window.to)
        return if (from == to) from else "$from – $to"
    }

    fun categoryLabel(categoryId: String): String =
        categoryId.replace('_', ' ').trim().replaceFirstChar { it.uppercase() }
}
