package com.personalfinance.tracker.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.AddCircle
import androidx.compose.material.icons.rounded.CloudUpload
import androidx.compose.material.icons.rounded.Dashboard
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.personalfinance.tracker.core.DashboardData
import com.personalfinance.tracker.core.DateFilter
import com.personalfinance.tracker.core.ImportRecord
import com.personalfinance.tracker.data.AppSettings
import com.personalfinance.tracker.data.SyncStatus
import com.personalfinance.tracker.data.db.PendingTransactionEntity
import com.personalfinance.tracker.data.db.PendingUploadEntity
import com.personalfinance.tracker.ui.screens.AddScreen
import com.personalfinance.tracker.ui.screens.DashboardScreen
import com.personalfinance.tracker.ui.screens.OnboardingScreen
import com.personalfinance.tracker.ui.screens.SettingsScreen
import com.personalfinance.tracker.ui.screens.SignInDialog
import com.personalfinance.tracker.ui.screens.UploadScreen
import kotlinx.coroutines.flow.collectLatest

@Composable
fun FinanceRoot(viewModel: AppViewModel) {
    val gate by viewModel.gate.collectAsStateWithLifecycle()
    val signInOverlay by viewModel.signInOverlay.collectAsStateWithLifecycle()
    val settings by viewModel.settings.collectAsStateWithLifecycle()
    val dashboard by viewModel.dashboard.collectAsStateWithLifecycle()
    val dateFilter by viewModel.dateFilter.collectAsStateWithLifecycle()
    val syncStatus by viewModel.syncStatus.collectAsStateWithLifecycle()
    val pendingTransactions by viewModel.pendingTransactions.collectAsStateWithLifecycle()
    val pendingUploads by viewModel.pendingUploads.collectAsStateWithLifecycle()
    val imports by viewModel.imports.collectAsStateWithLifecycle()
    val uploading by viewModel.uploading.collectAsStateWithLifecycle()
    val lastUsedAccount by viewModel.lastUsedAccount.collectAsStateWithLifecycle()

    val snackbarHostState = remember { SnackbarHostState() }
    LaunchedEffect(viewModel) {
        viewModel.messages.collectLatest { message ->
            snackbarHostState.currentSnackbarData?.dismiss()
            snackbarHostState.showSnackbar(message = message, duration = SnackbarDuration.Short)
        }
    }

    when (val gateValue = gate) {
        Gate.Loading -> LoadingScreen()
        is Gate.Onboarding -> OnboardingScreen(
            state = gateValue,
            onSubmit = viewModel::submitOnboarding,
            onFindDesktop = viewModel::findDesktop,
        )
        Gate.Main -> MainScreen(
            viewModel = viewModel,
            dashboard = dashboard,
            dateFilter = dateFilter,
            settings = settings,
            syncStatus = syncStatus,
            pendingTransactions = pendingTransactions,
            pendingUploads = pendingUploads,
            imports = imports,
            uploading = uploading,
            lastUsedAccount = lastUsedAccount,
            snackbarHostState = snackbarHostState,
        )
    }

    if (signInOverlay.visible) {
        SignInDialog(
            state = signInOverlay,
            onSubmit = viewModel::submitSignInOverlay,
            onFindDesktop = viewModel::findDesktop,
            onDismiss = viewModel::dismissSignIn,
        )
    }
}

@Composable
private fun LoadingScreen() {
    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background),
        contentAlignment = Alignment.Center,
    ) {
        CircularProgressIndicator()
    }
}

private data class TabSpec(val label: String, val icon: ImageVector)

@Composable
private fun MainScreen(
    viewModel: AppViewModel,
    dashboard: DashboardData?,
    dateFilter: DateFilter,
    settings: AppSettings,
    syncStatus: SyncStatus,
    pendingTransactions: List<PendingTransactionEntity>,
    pendingUploads: List<PendingUploadEntity>,
    imports: List<ImportRecord>,
    uploading: Boolean,
    lastUsedAccount: String,
    snackbarHostState: SnackbarHostState,
) {
    var selectedTab by rememberSaveable { mutableStateOf(0) }
    val stateHolder = rememberSaveableStateHolder()
    val tabs = remember {
        listOf(
            TabSpec("Dashboard", Icons.Rounded.Dashboard),
            TabSpec("Add", Icons.Rounded.AddCircle),
            TabSpec("Upload", Icons.Rounded.CloudUpload),
            TabSpec("Settings", Icons.Rounded.Settings),
        )
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        snackbarHost = { SnackbarHost(hostState = snackbarHostState) },
        bottomBar = {
            NavigationBar(
                containerColor = MaterialTheme.colorScheme.surface,
                tonalElevation = 0.dp,
            ) {
                tabs.forEachIndexed { index, tab ->
                    NavigationBarItem(
                        selected = selectedTab == index,
                        onClick = { selectedTab = index },
                        icon = { Icon(imageVector = tab.icon, contentDescription = tab.label) },
                        label = { Text(tab.label) },
                        alwaysShowLabel = true,
                    )
                }
            }
        },
    ) { innerPadding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding),
        ) {
            stateHolder.SaveableStateProvider(key = selectedTab) {
                when (selectedTab) {
                    0 -> DashboardScreen(
                        dashboard = dashboard,
                        settings = settings,
                        syncStatus = syncStatus,
                        pendingTransactions = pendingTransactions,
                        pendingUploads = pendingUploads,
                        dateFilter = dateFilter,
                        onCurrencySelected = viewModel::setCurrency,
                        onAccountSelected = viewModel::setAccount,
                        onDateFilterSelected = viewModel::setDateFilter,
                        onSyncNow = { viewModel.syncNow() },
                        onSignIn = viewModel::requestSignIn,
                    )
                    1 -> AddScreen(
                        dashboard = dashboard,
                        defaultAccount = lastUsedAccount,
                        pendingTransactions = pendingTransactions,
                        onQueue = viewModel::queueTransaction,
                        onDiscard = viewModel::discardPendingTransaction,
                    )
                    2 -> UploadScreen(
                        importing = uploading,
                        defaultAccount = lastUsedAccount,
                        accounts = dashboard?.accounts.orEmpty(),
                        uploads = pendingUploads,
                        imports = imports,
                        onUpload = viewModel::queueUpload,
                        onDiscardUpload = viewModel::discardPendingUpload,
                    )
                    else -> SettingsScreen(
                        settings = settings,
                        syncStatus = syncStatus,
                        onSyncNow = { viewModel.syncNow() },
                        onSignIn = viewModel::requestSignIn,
                        onUpdateServerUrl = viewModel::updateServerUrl,
                        onEraseLocalData = viewModel::disconnectAndErase,
                    )
                }
            }
        }
    }
}
