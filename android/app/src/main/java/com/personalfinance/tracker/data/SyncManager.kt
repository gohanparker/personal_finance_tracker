package com.personalfinance.tracker.data

import com.personalfinance.tracker.data.db.PendingTransactionEntity
import com.personalfinance.tracker.data.network.ApiClient
import com.personalfinance.tracker.data.network.ApiException
import com.personalfinance.tracker.data.network.DesktopDiscovery
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.util.Locale

data class SyncStatus(
    val syncing: Boolean = false,
    val lastError: String? = null,
    val lastSuccessAt: Long = 0L,
)

sealed interface SyncOutcome {
    data object Success : SyncOutcome
    data class AuthRequired(val message: String) : SyncOutcome
    data class Failed(val message: String) : SyncOutcome
    data class NotConfigured(val message: String) : SyncOutcome
}

class SyncManager(
    private val settingsRepo: SettingsRepository,
    private val repository: FinanceRepository,
    private val uploadStore: PendingUploadStore,
    private val api: ApiClient,
    private val desktopDiscovery: DesktopDiscovery = DesktopDiscovery(),
) {
    private val mutex = Mutex()
    private val _status = MutableStateFlow(SyncStatus())
    val status: StateFlow<SyncStatus> = _status.asStateFlow()

    suspend fun sync(): SyncOutcome = mutex.withLock {
        withContext(Dispatchers.IO) { performSync() }
    }

    private suspend fun performSync(): SyncOutcome {
        val settings = settingsRepo.current()
        if (settings.serverUrl.isBlank()) {
            return SyncOutcome.NotConfigured("Set a desktop address and sign in to sync with the desktop.")
        }
        if (settings.token.isBlank()) {
            return SyncOutcome.AuthRequired("Sign in with your username and password to resume syncing.")
        }
        if (settings.tokenExpiresAt <= System.currentTimeMillis()) {
            return authExpired("Your session expired. Sign in with your username and password to reconnect.")
        }
        _status.update { it.copy(syncing = true) }
        var activeServerUrl = settings.serverUrl
        try {
            for (item in repository.pendingTransactionsToPush()) {
                try {
                    activeServerUrl = requestWithFailover(activeServerUrl) { endpoint ->
                        api.postTransaction(endpoint, settings.token, transactionPayload(item))
                    }.first
                    repository.markTransactionSent(item.transactionId)
                } catch (exc: ApiException) {
                    when (handleWriteFailure(exc)) {
                        FailureAction.CONTINUE -> {
                            repository.markTransactionFailed(
                                item.transactionId,
                                exc.message ?: "Rejected by the desktop app.",
                            )
                        }
                        FailureAction.AUTH -> {
                            return authExpired(exc.message ?: "Your session expired. Sign in with your username and password to reconnect.")
                        }
                        FailureAction.STOP -> {
                            return failed(exc.message ?: "Could not send changes to the desktop app.")
                        }
                    }
                }
            }

            for (upload in repository.pendingUploadsToPush()) {
                val file = File(upload.localPath)
                if (!file.exists()) {
                    repository.markUploadFailed(upload.id, "The saved file is missing on this phone.")
                    continue
                }
                try {
                    activeServerUrl = requestWithFailover(activeServerUrl) { endpoint ->
                        api.uploadStatement(
                            endpoint,
                            settings.token,
                            upload.accountId,
                            upload.fileName,
                            file,
                        )
                    }.first
                    repository.deletePendingUpload(upload.id)
                    uploadStore.delete(upload.localPath)
                } catch (exc: ApiException) {
                    when (handleWriteFailure(exc)) {
                        FailureAction.CONTINUE -> {
                            repository.markUploadFailed(
                                upload.id,
                                exc.message ?: "Rejected by the desktop app.",
                            )
                        }
                        FailureAction.AUTH -> {
                            return authExpired(exc.message ?: "Your session expired. Sign in with your username and password to reconnect.")
                        }
                        FailureAction.STOP -> {
                            return failed(exc.message ?: "Could not upload to the desktop app.")
                        }
                    }
                }
            }

            val (connectedUrl, snapshot) = requestWithFailover(activeServerUrl) { endpoint ->
                api.sync(endpoint, settings.token)
            }
            activeServerUrl = connectedUrl
            repository.applySnapshot(snapshot)
            val now = System.currentTimeMillis()
            settingsRepo.updateAfterSync(now, snapshot.defaultCurrency, snapshot.householdId)
            _status.update { it.copy(syncing = false, lastError = null, lastSuccessAt = now) }
            return SyncOutcome.Success
        } catch (exc: ApiException) {
            if (exc.statusCode == 401) {
                return authExpired(exc.message ?: "Your session expired. Sign in with your username and password to reconnect.")
            }
            return failed(exc.message ?: "Could not sync with the desktop app.")
        } catch (exc: Exception) {
            return failed("Sync failed. Your data is safe on this phone; try again shortly.")
        } finally {
            _status.update { it.copy(syncing = false) }
        }
    }

    private suspend fun <T> requestWithFailover(
        preferredUrl: String,
        request: (String) -> T,
    ): Pair<String, T> {
        val candidates = LinkedHashSet<String>().apply { add(preferredUrl) }
        var nextIndex = 0
        var discoveryAttempted = false
        var lastError: ApiException? = null
        while (true) {
            if (nextIndex >= candidates.size) {
                if (discoveryAttempted) {
                    throw lastError ?: ApiException(0, "desktop_unavailable", "No desktop is available.")
                }
                discoveryAttempted = true
                desktopDiscovery.discoverAll().forEach { candidates.add(it.url) }
                if (nextIndex >= candidates.size) {
                    throw lastError ?: ApiException(0, "desktop_unavailable", "No desktop is available.")
                }
            }
            val endpoint = candidates.elementAt(nextIndex++)
            try {
                val result = request(endpoint)
                if (endpoint != preferredUrl) settingsRepo.updateServerUrl(endpoint)
                return endpoint to result
            } catch (exc: ApiException) {
                if (exc.statusCode !in setOf(0, 401, 409, 503)) throw exc
                lastError = exc
            }
        }
    }

    private enum class FailureAction { CONTINUE, AUTH, STOP }

    private fun handleWriteFailure(exc: ApiException): FailureAction = when {
        exc.statusCode == 401 -> FailureAction.AUTH
        exc.statusCode == 400 || exc.statusCode == 413 || exc.statusCode == 415 -> FailureAction.CONTINUE
        else -> FailureAction.STOP
    }

    private suspend fun authExpired(message: String): SyncOutcome.AuthRequired {
        settingsRepo.clearToken()
        _status.update { it.copy(syncing = false, lastError = message) }
        return SyncOutcome.AuthRequired(message)
    }

    private fun failed(message: String): SyncOutcome.Failed {
        _status.update { it.copy(syncing = false, lastError = message) }
        return SyncOutcome.Failed(message)
    }

    fun transactionPayload(item: PendingTransactionEntity): JSONObject =
        JSONObject().apply {
            put("transaction_id", item.transactionId)
            put("date", item.date)
            put("description", item.description)
            put("amount", String.format(Locale.US, "%.2f", item.amount))
            put("type", item.transactionType)
            put("account", item.accountId)
            put("currency", item.currency)
            if (!item.categoryInput.isNullOrBlank()) put("category", item.categoryInput)
            if (!item.counterparty.isNullOrBlank()) put("counterparty", item.counterparty)
        }

    suspend fun clearLocalData() {
        mutex.withLock {
            repository.clearAll()
            uploadStore.clear()
            settingsRepo.clearAll()
            _status.value = SyncStatus()
        }
    }
}
