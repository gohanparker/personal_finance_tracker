package com.personalfinance.tracker.ui

import android.app.Application
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.personalfinance.tracker.core.DashboardCalculator
import com.personalfinance.tracker.core.DashboardData
import com.personalfinance.tracker.core.ImportRecord
import com.personalfinance.tracker.core.Transaction
import com.personalfinance.tracker.core.Validation
import com.personalfinance.tracker.data.AppSettings
import com.personalfinance.tracker.data.SnapshotMeta
import com.personalfinance.tracker.data.ServiceLocator
import com.personalfinance.tracker.data.SyncOutcome
import com.personalfinance.tracker.data.SyncStatus
import com.personalfinance.tracker.data.UploadException
import com.personalfinance.tracker.data.db.PendingState
import com.personalfinance.tracker.data.db.PendingTransactionEntity
import com.personalfinance.tracker.data.db.PendingUploadEntity
import com.personalfinance.tracker.data.db.toModel
import com.personalfinance.tracker.data.network.ApiException
import com.personalfinance.tracker.work.SyncScheduler
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.UUID

sealed interface Gate {
    data object Loading : Gate
    data class Onboarding(
        val prefillUrl: String = "",
        val notice: String? = null,
        val busy: Boolean = false,
        val error: String? = null,
    ) : Gate
    data object Main : Gate
}

class AppViewModel(application: Application) : AndroidViewModel(application) {
    private val appContext = application.applicationContext
    private val settingsRepo = ServiceLocator.settings(appContext)
    private val repository = ServiceLocator.repository(appContext)
    private val uploadStore = ServiceLocator.uploadStore(appContext)
    private val syncManager = ServiceLocator.syncManager(appContext)
    private val api = ServiceLocator.api()

    private val _gate = MutableStateFlow<Gate>(Gate.Loading)
    val gate: StateFlow<Gate> = _gate.asStateFlow()

    private val _messages = MutableSharedFlow<String>(extraBufferCapacity = 8)
    val messages: SharedFlow<String> = _messages.asSharedFlow()

    private val _selectedCurrency = MutableStateFlow("")
    val selectedCurrency: StateFlow<String> = _selectedCurrency.asStateFlow()

    private val _selectedAccount = MutableStateFlow<String?>(null)
    val selectedAccount: StateFlow<String?> = _selectedAccount.asStateFlow()

    private val _uploading = MutableStateFlow(false)
    val uploading: StateFlow<Boolean> = _uploading.asStateFlow()

    private val _lastUsedAccount = MutableStateFlow("")
    val lastUsedAccount: StateFlow<String> = _lastUsedAccount.asStateFlow()

    val settings: StateFlow<AppSettings> = settingsRepo.settings
        .stateIn(viewModelScope, SharingStarted.Eagerly, AppSettings())

    val syncStatus: StateFlow<SyncStatus> = syncManager.status

    private val transactions: StateFlow<List<Transaction>> =
        repository.observeTransactions().stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())

    val pendingTransactions: StateFlow<List<PendingTransactionEntity>> =
        repository.observePendingTransactions().stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())

    val pendingUploads: StateFlow<List<PendingUploadEntity>> =
        repository.observePendingUploads().stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())

    val imports: StateFlow<List<ImportRecord>> =
        repository.observeImports().stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())

    private val meta: StateFlow<SnapshotMeta> =
        repository.observeMeta().stateIn(viewModelScope, SharingStarted.Eagerly, SnapshotMeta())

    private val filters = combine(_selectedCurrency, _selectedAccount) { currency, account ->
        currency to account
    }

    val dashboard: StateFlow<DashboardData?> = combine(
        transactions,
        pendingTransactions,
        meta,
        settings,
        filters,
    ) { cached, pending, metaValue, settingsValue, filter ->
        val pendingModels = pending.map { it.toModel() }
        val pendingIds = pendingModels.mapTo(HashSet()) { it.transactionId }
        val merged = pendingModels + cached.filter { it.transactionId !in pendingIds }
        DashboardCalculator.compute(
            allTransactions = merged,
            preferredCurrency = filter.first,
            preferredAccount = filter.second,
            defaultCurrency = settingsValue.defaultCurrency.ifBlank { "AUD" },
            extraAccounts = metaValue.accounts,
            extraCurrencies = metaValue.currencies,
        )
    }.stateIn(viewModelScope, SharingStarted.Eagerly, null)

    private var followUpJob: Job? = null
    private var lastSyncAttemptAt = 0L

    init {
        viewModelScope.launch {
            val current = settingsRepo.current()
            val now = System.currentTimeMillis()
            when {
                current.hasValidSession(now) -> {
                    _gate.value = Gate.Main
                    runSync(userInitiated = false)
                }
                current.serverUrl.isNotBlank() && current.token.isNotBlank() -> {
                    settingsRepo.clearToken()
                    _gate.value = Gate.Onboarding(
                        prefillUrl = current.serverUrl,
                        notice = "Your session expired. Enter your PIN to reconnect.",
                    )
                }
                current.serverUrl.isNotBlank() -> {
                    _gate.value = Gate.Onboarding(prefillUrl = current.serverUrl)
                }
                else -> _gate.value = Gate.Onboarding()
            }
        }

        viewModelScope.launch {
            settingsRepo.settings.collect { current ->
                val gateValue = _gate.value
                if (gateValue is Gate.Main && current.serverUrl.isNotBlank() && current.token.isBlank()) {
                    followUpJob?.cancel()
                    _gate.value = Gate.Onboarding(
                        prefillUrl = current.serverUrl,
                        notice = "Your session expired. Enter your PIN to reconnect.",
                    )
                }
            }
        }
    }

    fun onAppForeground() {
        if (_gate.value !is Gate.Main) return
        val now = System.currentTimeMillis()
        if (now - lastSyncAttemptAt < 5_000) return
        lastSyncAttemptAt = now
        syncNow(userInitiated = false)
    }

    fun syncNow(userInitiated: Boolean = true) {
        viewModelScope.launch { runSync(userInitiated) }
    }

    private suspend fun runSync(userInitiated: Boolean) {
        lastSyncAttemptAt = System.currentTimeMillis()
        val outcome = syncManager.sync()
        handleSyncOutcome(outcome, userInitiated)
        if (outcome is SyncOutcome.Success &&
            pendingTransactions.value.any { it.state == PendingState.SENT }
        ) {
            scheduleFollowUpSync()
        }
    }

    private suspend fun handleSyncOutcome(outcome: SyncOutcome, userInitiated: Boolean) {
        when (outcome) {
            is SyncOutcome.Success -> {
                if (userInitiated) emitMessage("Synced with desktop")
            }
            is SyncOutcome.AuthRequired -> {
                val current = settingsRepo.current()
                _gate.value = Gate.Onboarding(prefillUrl = current.serverUrl, notice = outcome.message)
            }
            is SyncOutcome.Failed -> {
                if (userInitiated) emitMessage(outcome.message)
            }
            is SyncOutcome.NotConfigured -> {
                val current = settingsRepo.current()
                if (current.serverUrl.isNotBlank()) {
                    _gate.value = Gate.Onboarding(
                        prefillUrl = current.serverUrl,
                        notice = "Enter your PIN to reconnect.",
                    )
                }
            }
        }
    }

    private fun scheduleFollowUpSync() {
        if (followUpJob?.isActive == true) return
        followUpJob = viewModelScope.launch {
            repeat(3) {
                delay(11_000)
                if (_gate.value !is Gate.Main) return@launch
                val outcome = syncManager.sync()
                if (outcome is SyncOutcome.AuthRequired) {
                    val current = settingsRepo.current()
                    _gate.value = Gate.Onboarding(prefillUrl = current.serverUrl, notice = outcome.message)
                    return@launch
                }
                val stillWaiting = outcome is SyncOutcome.Success &&
                    pendingTransactions.value.any { it.state == PendingState.SENT }
                if (!stillWaiting) return@launch
            }
        }
    }

    fun signIn(rawUrl: String, pin: String) {
        viewModelScope.launch {
            val url = Validation.normalizeServerUrl(rawUrl)
            if (url == null) {
                _gate.value = Gate.Onboarding(
                    prefillUrl = rawUrl,
                    error = "Enter a valid server address, like http://100.64.0.10:8502",
                )
                return@launch
            }
            if (pin.isBlank()) {
                _gate.value = Gate.Onboarding(prefillUrl = url, error = "Enter your PIN.")
                return@launch
            }
            _gate.value = Gate.Onboarding(prefillUrl = url, busy = true)
            try {
                val result = withContext(Dispatchers.IO) { api.login(url, pin) }
                settingsRepo.saveSession(
                    serverUrl = url,
                    token = result.token,
                    expiresAt = result.expiresAt,
                    householdId = result.householdId,
                    defaultCurrency = result.defaultCurrency.ifBlank { "AUD" },
                )
                _gate.value = Gate.Main
                runSync(userInitiated = false)
            } catch (exc: ApiException) {
                val message = when (exc.statusCode) {
                    401 -> "Incorrect PIN. Try again."
                    429 -> "Too many incorrect attempts. Wait a few minutes and try again."
                    else -> exc.message ?: "Could not connect to the desktop app."
                }
                _gate.value = Gate.Onboarding(prefillUrl = url, error = message)
            } catch (exc: Exception) {
                _gate.value = Gate.Onboarding(
                    prefillUrl = url,
                    error = "Could not connect to the desktop app.",
                )
            }
        }
    }

    fun signOutForReauth() {
        viewModelScope.launch {
            followUpJob?.cancel()
            val current = settingsRepo.current()
            _gate.value = Gate.Onboarding(
                prefillUrl = current.serverUrl,
                notice = "Enter your PIN to reconnect.",
            )
            settingsRepo.clearToken()
        }
    }

    fun disconnectAndErase() {
        viewModelScope.launch {
            followUpJob?.cancel()
            SyncScheduler.cancelAll(appContext)
            syncManager.clearLocalData()
            _selectedCurrency.value = ""
            _selectedAccount.value = null
            SyncScheduler.schedulePeriodic(appContext)
            _gate.value = Gate.Onboarding()
        }
    }

    fun setCurrency(currency: String) {
        _selectedCurrency.value = currency
    }

    fun setAccount(account: String?) {
        _selectedAccount.value = account?.takeIf { it.isNotBlank() }
    }

    fun queueTransaction(
        type: String,
        amount: Double,
        date: String,
        description: String,
        account: String,
        category: String,
        counterparty: String,
    ) {
        viewModelScope.launch {
            val accountId = Validation.slugifyAccount(account)
            if (accountId.isBlank()) {
                emitMessage("Enter an account name.")
                return@launch
            }
            if (type != "expense" && type != "income") return@launch
            if (amount <= 0.0 || !amount.isFinite()) {
                emitMessage("Enter an amount greater than 0.")
                return@launch
            }
            if (!Validation.isValidIsoDate(date)) {
                emitMessage("Choose a valid date.")
                return@launch
            }
            val cleanDescription = description.trim().replace(Regex("\\s+"), " ")
            if (cleanDescription.isBlank()) {
                emitMessage("Enter a description.")
                return@launch
            }
            val currentSettings = settingsRepo.current()
            val currency = dashboard.value?.currency?.takeIf { it.isNotBlank() }
                ?: _selectedCurrency.value.takeIf { it.isNotBlank() }
                ?: currentSettings.defaultCurrency.ifBlank { "AUD" }
            val entity = PendingTransactionEntity(
                transactionId = UUID.randomUUID().toString(),
                date = date,
                description = cleanDescription,
                counterparty = counterparty.trim().replace(Regex("\\s+"), " ").ifBlank { null },
                categoryInput = Validation.slugifyCategory(category).ifBlank { null },
                transactionType = type,
                amount = Math.round(amount * 100.0) / 100.0,
                currency = currency,
                accountId = accountId,
                createdAt = System.currentTimeMillis(),
                state = PendingState.QUEUED,
                error = null,
            )
            repository.addPendingTransaction(entity)
            _lastUsedAccount.value = account.trim()
            emitMessage("Saved on phone. Syncing to desktop…")
            SyncScheduler.syncSoon(appContext)
            runSync(userInitiated = false)
            scheduleFollowUpSync()
        }
    }

    fun discardPendingTransaction(item: PendingTransactionEntity) {
        if (item.state == PendingState.SENT) return
        viewModelScope.launch { repository.deletePendingTransaction(item.transactionId) }
    }

    fun queueUpload(uri: Uri, account: String) {
        val accountId = Validation.slugifyAccount(account)
        if (accountId.isBlank()) {
            emitMessage("Enter an account name before choosing a file.")
            return
        }
        if (_uploading.value) return
        viewModelScope.launch {
            _uploading.value = true
            try {
                val stored = withContext(Dispatchers.IO) { uploadStore.copyFromUri(uri) }
                val entity = PendingUploadEntity(
                    id = UUID.randomUUID().toString(),
                    accountId = accountId,
                    fileName = stored.fileName,
                    sizeBytes = stored.sizeBytes,
                    localPath = stored.file.absolutePath,
                    createdAt = System.currentTimeMillis(),
                    state = PendingState.QUEUED,
                    error = null,
                )
                repository.addPendingUpload(entity)
                _lastUsedAccount.value = account.trim()
                emitMessage("Statement saved on phone. Syncing to desktop…")
                SyncScheduler.syncSoon(appContext)
                runSync(userInitiated = false)
                scheduleFollowUpSync()
            } catch (exc: UploadException) {
                emitMessage(exc.message ?: "Could not read that file.")
            } catch (exc: Exception) {
                emitMessage("Could not save that file on the phone.")
            } finally {
                _uploading.value = false
            }
        }
    }

    fun discardPendingUpload(item: PendingUploadEntity) {
        viewModelScope.launch {
            repository.deletePendingUpload(item.id)
            withContext(Dispatchers.IO) { uploadStore.delete(item.localPath) }
        }
    }

    private fun emitMessage(text: String) {
        _messages.tryEmit(text)
    }
}
