package com.personalfinance.tracker.ui

import android.app.Application
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.personalfinance.tracker.core.DashboardCalculator
import com.personalfinance.tracker.core.DashboardData
import com.personalfinance.tracker.core.DateFilter
import com.personalfinance.tracker.core.DateFilters
import com.personalfinance.tracker.core.ImportRecord
import com.personalfinance.tracker.core.SessionPolicy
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
import com.personalfinance.tracker.data.network.DesktopDiscovery
import com.personalfinance.tracker.data.network.DiscoveredDesktop
import com.personalfinance.tracker.data.network.LoginResult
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
import java.time.LocalDate
import java.util.UUID

private const val USERNAME_HINT =
    "Username must be 3 to 32 characters using letters, numbers, dots, dashes or underscores."
private const val PASSWORD_HINT = "Password must be 12 to 128 characters."
private const val ADDRESS_HINT = "Enter a valid desktop address, like http://192.168.0.8:8502"
private const val GENERIC_AUTH_ERROR = "Could not connect to the desktop app."

enum class AuthAction { LOGIN, REGISTER }

sealed interface Gate {
    data object Loading : Gate
    data class Onboarding(
        val prefillUrl: String = "",
        val prefillUsername: String = "",
        val notice: String? = null,
        val busyAction: AuthAction? = null,
        val discovering: Boolean = false,
        val discoveryFailed: Boolean = false,
        val error: String? = null,
        val manualAddressRequired: Boolean = false,
        val discoveredName: String? = null,
        val desktopAccountConfigured: Boolean? = null,
    ) : Gate
    data object Main : Gate
}

data class SignInOverlayState(
    val visible: Boolean = false,
    val prefillUrl: String = "",
    val prefillUsername: String = "",
    val busyAction: AuthAction? = null,
    val discovering: Boolean = false,
    val discoveryFailed: Boolean = false,
    val error: String? = null,
    val manualAddressRequired: Boolean = false,
    val discoveredName: String? = null,
    val desktopAccountConfigured: Boolean? = null,
)

private data class AuthValidation(
    val url: String? = null,
    val username: String = "",
    val password: String = "",
    val error: String? = null,
    val manualAddress: Boolean = false,
)

private data class DashboardFilters(
    val currency: String,
    val account: String?,
    val dateFilter: DateFilter,
    val today: LocalDate,
)

class AppViewModel(application: Application) : AndroidViewModel(application) {
    private val appContext = application.applicationContext
    private val settingsRepo = ServiceLocator.settings(appContext)
    private val repository = ServiceLocator.repository(appContext)
    private val uploadStore = ServiceLocator.uploadStore(appContext)
    private val syncManager = ServiceLocator.syncManager(appContext)
    private val api = ServiceLocator.api()
    private val desktopDiscovery = DesktopDiscovery()
    private var discoveredDesktops: List<DiscoveredDesktop> = emptyList()

    private val _gate = MutableStateFlow<Gate>(Gate.Loading)
    val gate: StateFlow<Gate> = _gate.asStateFlow()

    private val _signInOverlay = MutableStateFlow(SignInOverlayState())
    val signInOverlay: StateFlow<SignInOverlayState> = _signInOverlay.asStateFlow()

    private val _messages = MutableSharedFlow<String>(extraBufferCapacity = 8)
    val messages: SharedFlow<String> = _messages.asSharedFlow()

    private val _selectedCurrency = MutableStateFlow("")
    val selectedCurrency: StateFlow<String> = _selectedCurrency.asStateFlow()

    private val _selectedAccount = MutableStateFlow<String?>(null)
    val selectedAccount: StateFlow<String?> = _selectedAccount.asStateFlow()

    private val _dateFilter = MutableStateFlow<DateFilter>(DateFilter.All)
    val dateFilter: StateFlow<DateFilter> = _dateFilter.asStateFlow()

    private val _today = MutableStateFlow(LocalDate.now())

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

    private val filters = combine(
        _selectedCurrency,
        _selectedAccount,
        _dateFilter,
        _today,
    ) { currency, account, dateFilter, today ->
        DashboardFilters(
            currency = currency,
            account = account,
            dateFilter = dateFilter,
            today = today,
        )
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
        val dateWindow = DateFilters.resolve(filter.dateFilter, filter.today)
        DashboardCalculator.compute(
            allTransactions = merged,
            preferredCurrency = filter.currency,
            preferredAccount = filter.account,
            defaultCurrency = settingsValue.defaultCurrency.ifBlank { "AUD" },
            extraAccounts = metaValue.accounts,
            extraCurrencies = metaValue.currencies,
            dateFrom = dateWindow?.from,
            dateTo = dateWindow?.to,
        )
    }.stateIn(viewModelScope, SharingStarted.Eagerly, null)

    private var followUpJob: Job? = null
    private var appInForeground = false
    private var wasBackgrounded = false
    private var discoveryGeneration = 0

    init {
        viewModelScope.launch {
            val current = settingsRepo.current()
            val now = System.currentTimeMillis()
            val keepLocalView = SessionPolicy.keepLocalView(
                hasValidSession = current.hasValidSession(now),
                lastSyncAt = current.lastSyncAt,
                hasLocalData = repository.hasLocalData(),
            )
            if (keepLocalView) {
                _gate.value = Gate.Main
                when {
                    current.hasValidSession(now) -> runSync(userInitiated = false)
                    current.token.isNotBlank() -> settingsRepo.clearToken()
                }
            } else {
                val hadExpiredSession = current.token.isNotBlank()
                if (hadExpiredSession) settingsRepo.clearToken()
                _gate.value = Gate.Onboarding(
                    prefillUrl = current.serverUrl,
                    prefillUsername = current.username,
                    notice = if (hadExpiredSession) {
                        "Your session expired. Sign in with your username and password to reconnect."
                    } else {
                        null
                    },
                )
                startDiscovery()
            }
        }
    }

    fun onAppForeground() {
        appInForeground = true
        _today.value = LocalDate.now()
        // Cold-start sync is handled by init once the gate is known; every return
        // from background triggers a fresh sync right away.
        if (!wasBackgrounded) return
        wasBackgrounded = false
        viewModelScope.launch {
            if (_gate.value !is Gate.Main) return@launch
            val current = settingsRepo.current()
            if (!current.hasValidSession()) return@launch
            runSync(userInitiated = false)
        }
    }

    fun onAppBackground() {
        appInForeground = false
        wasBackgrounded = true
        // Don't keep polling after the user leaves the app; the next foreground
        // sync will refresh pending rows instead.
        followUpJob?.cancel()
        followUpJob = null
    }

    fun syncNow(userInitiated: Boolean = true) {
        viewModelScope.launch {
            if (userInitiated) {
                val current = settingsRepo.current()
                if (!current.hasValidSession()) {
                    if (_gate.value is Gate.Main) requestSignIn()
                    return@launch
                }
            }
            runSync(userInitiated)
        }
    }

    private suspend fun runSync(userInitiated: Boolean) {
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
                if (canKeepCachedView(current)) {
                    if (userInitiated) emitMessage(outcome.message)
                } else {
                    _gate.value = Gate.Onboarding(
                        prefillUrl = current.serverUrl,
                        prefillUsername = current.username,
                        notice = outcome.message,
                    )
                    startDiscovery()
                }
            }
            is SyncOutcome.Failed -> {
                if (userInitiated) emitMessage(outcome.message)
            }
            is SyncOutcome.NotConfigured -> {
                val current = settingsRepo.current()
                if (canKeepCachedView(current)) {
                    if (userInitiated) emitMessage("Sign in to sync with the desktop.")
                } else {
                    _gate.value = Gate.Onboarding(
                        prefillUrl = current.serverUrl,
                        prefillUsername = current.username,
                        notice = "Sign in with your username and password to reconnect.",
                    )
                    startDiscovery()
                }
            }
        }
    }

    private suspend fun canKeepCachedView(current: AppSettings): Boolean =
        SessionPolicy.keepLocalView(
            hasValidSession = current.hasValidSession(),
            lastSyncAt = current.lastSyncAt,
            hasLocalData = repository.hasLocalData(),
        )

    private fun scheduleFollowUpSync() {
        if (followUpJob?.isActive == true) return
        followUpJob = viewModelScope.launch {
            repeat(3) {
                delay(11_000)
                if (!appInForeground || _gate.value !is Gate.Main) return@launch
                val outcome = syncManager.sync()
                if (outcome is SyncOutcome.AuthRequired) {
                    handleSyncOutcome(outcome, userInitiated = false)
                    return@launch
                }
                val stillWaiting = outcome is SyncOutcome.Success &&
                    pendingTransactions.value.any { it.state == PendingState.SENT }
                if (!stillWaiting) return@launch
            }
        }
    }

    private fun startDiscovery() {
        val generation: Int
        when {
            _gate.value is Gate.Onboarding -> {
                val state = _gate.value as Gate.Onboarding
                if (state.busyAction != null) return
                generation = ++discoveryGeneration
                _gate.value = state.copy(discovering = true, discoveryFailed = false)
            }
            _signInOverlay.value.visible -> {
                val state = _signInOverlay.value
                if (state.busyAction != null) return
                generation = ++discoveryGeneration
                _signInOverlay.value = state.copy(discovering = true, discoveryFailed = false)
            }
            else -> return
        }
        viewModelScope.launch {
            val found = desktopDiscovery.discoverAll()
            if (generation != discoveryGeneration) return@launch
            discoveredDesktops = found
            applyDiscoveryResult(found)
        }
    }

    private fun applyDiscoveryResult(foundDesktops: List<DiscoveredDesktop>) {
        val found = foundDesktops.firstOrNull()
        val onboarding = _gate.value
        if (onboarding is Gate.Onboarding) {
            if (onboarding.busyAction != null) return
            _gate.value = if (found != null) {
                onboarding.copy(
                    prefillUrl = found.url,
                    discovering = false,
                    discoveryFailed = false,
                    manualAddressRequired = false,
                    error = null,
                    discoveredName = found.name.ifBlank { null },
                    desktopAccountConfigured = foundDesktops.any { it.accountConfigured },
                )
            } else {
                onboarding.copy(
                    discovering = false,
                    discoveryFailed = true,
                    manualAddressRequired = true,
                    discoveredName = null,
                    desktopAccountConfigured = null,
                )
            }
            return
        }
        val overlay = _signInOverlay.value
        if (overlay.visible) {
            if (overlay.busyAction != null) return
            _signInOverlay.value = if (found != null) {
                overlay.copy(
                    prefillUrl = found.url,
                    discovering = false,
                    discoveryFailed = false,
                    manualAddressRequired = false,
                    error = null,
                    discoveredName = found.name.ifBlank { null },
                    desktopAccountConfigured = foundDesktops.any { it.accountConfigured },
                )
            } else {
                overlay.copy(
                    discovering = false,
                    discoveryFailed = true,
                    manualAddressRequired = true,
                    discoveredName = null,
                    desktopAccountConfigured = null,
                )
            }
        }
    }

    fun findDesktop() {
        startDiscovery()
    }

    private fun validateAuthInput(
        action: AuthAction,
        rawUrl: String,
        fallbackUrl: String,
        rawUsername: String,
        rawPassword: String,
    ): AuthValidation {
        val urlInput = rawUrl.trim().ifBlank { fallbackUrl.trim() }
        val normalizedUrl = Validation.normalizeServerUrl(urlInput)
            ?: return AuthValidation(error = ADDRESS_HINT, manualAddress = true)
        val username = Validation.normalizeUsername(rawUsername)
        val password = rawPassword
        if (username.isBlank()) {
            return AuthValidation(url = normalizedUrl, username = username, error = "Enter your username.")
        }
        if (action == AuthAction.REGISTER && !Validation.isValidUsername(username)) {
            return AuthValidation(url = normalizedUrl, username = username, error = USERNAME_HINT)
        }
        if (password.isBlank()) {
            return AuthValidation(url = normalizedUrl, username = username, error = "Enter your password.")
        }
        if (action == AuthAction.REGISTER && password.length !in 12..128) {
            return AuthValidation(url = normalizedUrl, username = username, error = PASSWORD_HINT)
        }
        return AuthValidation(url = normalizedUrl, username = username, password = password)
    }

    private fun authErrorMessage(exc: ApiException): String = when (exc.code) {
        "invalid_credentials", "unauthorized" -> "Incorrect username or password. Try again."
        "account_exists" -> "The shared database already has an account. Use Log in instead."
        "account_not_setup" -> "No account exists in the shared database yet. Use Create account to make one."
        "rate_limited" -> "Too many incorrect attempts. Wait a few minutes and try again."
        "invalid_username" -> USERNAME_HINT
        "invalid_password" -> PASSWORD_HINT
        "username_required" -> "Enter your username."
        "password_required" -> "Enter your password."
        else -> when {
            exc.statusCode == 0 ->
                "Can't reach the desktop app. Check the laptop is on and the address is right."
            exc.statusCode == 401 -> "Incorrect username or password. Try again."
            exc.statusCode == 429 -> "Too many incorrect attempts. Wait a few minutes and try again."
            else -> exc.message ?: GENERIC_AUTH_ERROR
        }
    }

    private fun authenticateAcrossDesktops(
        action: AuthAction,
        preferredUrl: String,
        username: String,
        password: String,
    ): Pair<String, LoginResult> {
        val candidates = LinkedHashSet<String>().apply {
            add(preferredUrl)
            discoveredDesktops.forEach { add(it.url) }
        }
        var lastError: ApiException? = null
        for (candidate in candidates) {
            try {
                val result = when (action) {
                    AuthAction.LOGIN -> api.login(candidate, username, password)
                    AuthAction.REGISTER -> api.register(candidate, username, password)
                }
                return candidate to result
            } catch (exc: ApiException) {
                lastError = exc
                if (exc.statusCode !in setOf(0, 401, 409, 503)) throw exc
            }
        }
        throw lastError ?: ApiException(0, "desktop_unavailable", GENERIC_AUTH_ERROR)
    }

    fun submitOnboarding(action: AuthAction, rawUrl: String, username: String, password: String) {
        viewModelScope.launch {
            val state = _gate.value as? Gate.Onboarding ?: return@launch
            if (state.busyAction != null) return@launch
            discoveryGeneration++
            val validation = validateAuthInput(action, rawUrl, state.prefillUrl, username, password)
            if (validation.error != null || validation.url == null) {
                _gate.value = state.copy(
                    prefillUrl = validation.url ?: rawUrl,
                    prefillUsername = validation.username.ifBlank { username },
                    busyAction = null,
                    discovering = false,
                    error = validation.error,
                    manualAddressRequired = state.manualAddressRequired || validation.manualAddress,
                )
                return@launch
            }
            val url = validation.url
            val cleanUsername = validation.username
            _gate.value = state.copy(
                prefillUrl = url,
                prefillUsername = cleanUsername,
                busyAction = action,
                discovering = false,
                error = null,
            )
            try {
                val (connectedUrl, result) = withContext(Dispatchers.IO) {
                    authenticateAcrossDesktops(action, url, cleanUsername, validation.password)
                }
                settingsRepo.saveSession(
                    serverUrl = connectedUrl,
                    username = result.username.ifBlank { cleanUsername },
                    userId = result.userId,
                    token = result.token,
                    expiresAt = result.expiresAt,
                    householdId = result.householdId,
                    defaultCurrency = result.defaultCurrency.ifBlank { "AUD" },
                )
                _gate.value = Gate.Main
                runSync(userInitiated = false)
            } catch (exc: ApiException) {
                val latest = _gate.value as? Gate.Onboarding ?: return@launch
                _gate.value = latest.copy(
                    prefillUrl = url,
                    prefillUsername = cleanUsername,
                    busyAction = null,
                    discovering = false,
                    error = authErrorMessage(exc),
                    manualAddressRequired = latest.manualAddressRequired || exc.statusCode == 0,
                )
            } catch (exc: Exception) {
                val latest = _gate.value as? Gate.Onboarding ?: return@launch
                _gate.value = latest.copy(
                    prefillUrl = url,
                    prefillUsername = cleanUsername,
                    busyAction = null,
                    discovering = false,
                    error = GENERIC_AUTH_ERROR,
                    manualAddressRequired = true,
                )
            }
        }
    }

    fun requestSignIn() {
        viewModelScope.launch {
            val current = settingsRepo.current()
            val needsDiscovery = true
            discoveryGeneration++
            _signInOverlay.value = SignInOverlayState(
                visible = true,
                prefillUrl = current.serverUrl,
                prefillUsername = current.username,
                discovering = needsDiscovery,
            )
            if (needsDiscovery) startDiscovery()
        }
    }

    fun dismissSignIn() {
        if (_signInOverlay.value.busyAction != null) return
        discoveryGeneration++
        _signInOverlay.value = SignInOverlayState()
    }

    fun submitSignInOverlay(action: AuthAction, rawUrl: String, username: String, password: String) {
        viewModelScope.launch {
            val state = _signInOverlay.value
            if (!state.visible || state.busyAction != null) return@launch
            discoveryGeneration++
            val validation = validateAuthInput(action, rawUrl, state.prefillUrl, username, password)
            if (validation.error != null || validation.url == null) {
                _signInOverlay.value = state.copy(
                    prefillUrl = validation.url ?: rawUrl,
                    prefillUsername = validation.username.ifBlank { username },
                    busyAction = null,
                    discovering = false,
                    error = validation.error,
                    manualAddressRequired = state.manualAddressRequired || validation.manualAddress,
                )
                return@launch
            }
            val url = validation.url
            val cleanUsername = validation.username
            _signInOverlay.value = state.copy(
                prefillUrl = url,
                prefillUsername = cleanUsername,
                busyAction = action,
                discovering = false,
                error = null,
            )
            try {
                val (connectedUrl, result) = withContext(Dispatchers.IO) {
                    authenticateAcrossDesktops(action, url, cleanUsername, validation.password)
                }
                settingsRepo.saveSession(
                    serverUrl = connectedUrl,
                    username = result.username.ifBlank { cleanUsername },
                    userId = result.userId,
                    token = result.token,
                    expiresAt = result.expiresAt,
                    householdId = result.householdId,
                    defaultCurrency = result.defaultCurrency.ifBlank { "AUD" },
                )
                _signInOverlay.value = SignInOverlayState()
                if (_gate.value !is Gate.Main) _gate.value = Gate.Main
                emitMessage("Signed in. Syncing now…")
                runSync(userInitiated = false)
            } catch (exc: ApiException) {
                val latest = _signInOverlay.value
                if (!latest.visible) return@launch
                _signInOverlay.value = latest.copy(
                    prefillUrl = url,
                    prefillUsername = cleanUsername,
                    busyAction = null,
                    discovering = false,
                    error = authErrorMessage(exc),
                    manualAddressRequired = latest.manualAddressRequired || exc.statusCode == 0,
                )
            } catch (exc: Exception) {
                val latest = _signInOverlay.value
                if (!latest.visible) return@launch
                _signInOverlay.value = latest.copy(
                    prefillUrl = url,
                    prefillUsername = cleanUsername,
                    busyAction = null,
                    discovering = false,
                    error = GENERIC_AUTH_ERROR,
                    manualAddressRequired = true,
                )
            }
        }
    }

    fun updateServerUrl(rawUrl: String) {
        viewModelScope.launch {
            val trimmed = rawUrl.trim()
            val current = settingsRepo.current()
            if (trimmed.isEmpty()) {
                settingsRepo.updateServerUrl("")
                if (current.serverUrl.isNotBlank()) {
                    emitMessage("Desktop address cleared. Cached data stays on this phone.")
                }
                return@launch
            }
            val normalized = Validation.normalizeServerUrl(trimmed)
            if (normalized == null) {
                emitMessage(ADDRESS_HINT)
                return@launch
            }
            settingsRepo.updateServerUrl(normalized)
            if (normalized != current.serverUrl.trimEnd('/')) {
                emitMessage(
                    if (current.hasValidSession()) {
                        "Desktop address updated. Sign in to sync with it."
                    } else {
                        "Desktop address updated."
                    },
                )
            } else {
                emitMessage("Desktop address saved.")
            }
        }
    }

    fun disconnectAndErase() {
        viewModelScope.launch {
            followUpJob?.cancel()
            discoveryGeneration++
            _signInOverlay.value = SignInOverlayState()
            SyncScheduler.cancelLegacySync(appContext)
            syncManager.clearLocalData()
            _selectedCurrency.value = ""
            _selectedAccount.value = null
            _dateFilter.value = DateFilter.All
            _today.value = LocalDate.now()
            _lastUsedAccount.value = ""
            _gate.value = Gate.Onboarding()
            startDiscovery()
        }
    }

    fun setCurrency(currency: String) {
        _selectedCurrency.value = currency
    }

    fun setAccount(account: String?) {
        _selectedAccount.value = account?.takeIf { it.isNotBlank() }
    }

    fun setDateFilter(filter: DateFilter) {
        _dateFilter.value = filter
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
            val canSyncNow = currentSettings.hasValidSession()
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
            emitMessage(
                if (canSyncNow) "Saved on phone. Syncing to desktop…"
                else "Saved on phone. Sign in to sync to the desktop.",
            )
            runSync(userInitiated = false)
            if (canSyncNow) scheduleFollowUpSync()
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
                val currentSettings = settingsRepo.current()
                val canSyncNow = currentSettings.hasValidSession()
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
                emitMessage(
                    if (canSyncNow) "Statement saved on phone. Syncing to desktop…"
                    else "Statement saved on phone. Sign in to sync to the desktop.",
                )
                runSync(userInitiated = false)
                if (canSyncNow) scheduleFollowUpSync()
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
