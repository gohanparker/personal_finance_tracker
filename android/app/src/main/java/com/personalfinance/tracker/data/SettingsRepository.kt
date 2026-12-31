package com.personalfinance.tracker.data

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import java.io.IOException

private val Context.financeDataStore: DataStore<Preferences> by preferencesDataStore(name = "finance_settings")

data class AppSettings(
    val serverUrl: String = "",
    val username: String = "",
    val userId: String = "",
    val token: String = "",
    val tokenExpiresAt: Long = 0L,
    val householdId: String = "home",
    val lastSyncAt: Long = 0L,
    val defaultCurrency: String = "AUD",
) {
    fun hasValidSession(nowMillis: Long = System.currentTimeMillis()): Boolean =
        serverUrl.isNotBlank() && token.isNotBlank() && tokenExpiresAt > nowMillis
}

class SettingsRepository(private val context: Context) {
    private object Keys {
        val SERVER_URL = stringPreferencesKey("server_url")
        val USERNAME = stringPreferencesKey("username")
        val USER_ID = stringPreferencesKey("user_id")
        val TOKEN = stringPreferencesKey("token")
        val TOKEN_EXPIRES_AT = longPreferencesKey("token_expires_at")
        val HOUSEHOLD_ID = stringPreferencesKey("household_id")
        val LAST_SYNC_AT = longPreferencesKey("last_sync_at")
        val DEFAULT_CURRENCY = stringPreferencesKey("default_currency")
    }

    val settings: Flow<AppSettings> = context.financeDataStore.data
        .catch { exc ->
            if (exc is IOException) emit(emptyPreferences()) else throw exc
        }
        .map { prefs ->
            AppSettings(
                serverUrl = prefs[Keys.SERVER_URL].orEmpty(),
                username = prefs[Keys.USERNAME].orEmpty(),
                userId = prefs[Keys.USER_ID].orEmpty(),
                token = prefs[Keys.TOKEN].orEmpty(),
                tokenExpiresAt = prefs[Keys.TOKEN_EXPIRES_AT] ?: 0L,
                householdId = prefs[Keys.HOUSEHOLD_ID] ?: "home",
                lastSyncAt = prefs[Keys.LAST_SYNC_AT] ?: 0L,
                defaultCurrency = prefs[Keys.DEFAULT_CURRENCY] ?: "AUD",
            )
        }

    suspend fun current(): AppSettings = settings.first()

    suspend fun saveSession(
        serverUrl: String,
        username: String,
        userId: String,
        token: String,
        expiresAt: Long,
        householdId: String,
        defaultCurrency: String,
    ) {
        context.financeDataStore.edit { prefs ->
            prefs[Keys.SERVER_URL] = serverUrl
            if (username.isNotBlank()) prefs[Keys.USERNAME] = username
            if (userId.isNotBlank()) prefs[Keys.USER_ID] = userId
            prefs[Keys.TOKEN] = token
            prefs[Keys.TOKEN_EXPIRES_AT] = expiresAt
            prefs[Keys.HOUSEHOLD_ID] = householdId
            if (defaultCurrency.isNotBlank()) prefs[Keys.DEFAULT_CURRENCY] = defaultCurrency
        }
    }

    /**
     * Saves a new desktop address (or clears it when blank). Cached data, the last
     * sync time and the remembered username stay so the app keeps working offline.
     * Shared-database session tokens work on every synced desktop, so changing
     * the active address does not invalidate the session.
     */
    suspend fun updateServerUrl(serverUrl: String) {
        val normalized = serverUrl.trim().trimEnd('/')
        context.financeDataStore.edit { prefs ->
            val previous = prefs[Keys.SERVER_URL].orEmpty()
            if (normalized.isBlank()) {
                prefs.remove(Keys.SERVER_URL)
            } else {
                prefs[Keys.SERVER_URL] = normalized
            }
            if (normalized != previous && normalized.isBlank()) {
                prefs.remove(Keys.TOKEN)
                prefs[Keys.TOKEN_EXPIRES_AT] = 0L
            }
        }
    }

    suspend fun updateAfterSync(syncedAt: Long, defaultCurrency: String, householdId: String) {
        context.financeDataStore.edit { prefs ->
            prefs[Keys.LAST_SYNC_AT] = syncedAt
            if (defaultCurrency.isNotBlank()) prefs[Keys.DEFAULT_CURRENCY] = defaultCurrency
            if (householdId.isNotBlank()) prefs[Keys.HOUSEHOLD_ID] = householdId
        }
    }

    suspend fun clearToken() {
        context.financeDataStore.edit { prefs ->
            prefs.remove(Keys.TOKEN)
            prefs[Keys.TOKEN_EXPIRES_AT] = 0L
        }
    }

    suspend fun clearAll() {
        context.financeDataStore.edit { prefs -> prefs.clear() }
    }
}
