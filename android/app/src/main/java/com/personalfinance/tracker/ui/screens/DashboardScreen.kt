package com.personalfinance.tracker.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.CalendarMonth
import androidx.compose.material.icons.rounded.CloudDone
import androidx.compose.material.icons.rounded.CloudOff
import androidx.compose.material.icons.rounded.Lock
import androidx.compose.material.icons.rounded.Sync
import androidx.compose.material.icons.rounded.TrendingDown
import androidx.compose.material.icons.rounded.TrendingUp
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DatePickerDialog
import androidx.compose.material3.DateRangePicker
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberDateRangePickerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.personalfinance.tracker.core.DashboardData
import com.personalfinance.tracker.core.DateFilter
import com.personalfinance.tracker.core.DateFilters
import com.personalfinance.tracker.core.DateLabels
import com.personalfinance.tracker.core.DateRangePreset
import com.personalfinance.tracker.core.Labels
import com.personalfinance.tracker.core.MoneyFormat
import com.personalfinance.tracker.core.MonthlyPoint
import com.personalfinance.tracker.core.Transaction
import com.personalfinance.tracker.core.Validation
import com.personalfinance.tracker.data.AppSettings
import com.personalfinance.tracker.data.SyncStatus
import com.personalfinance.tracker.data.db.PendingState
import com.personalfinance.tracker.data.db.PendingTransactionEntity
import com.personalfinance.tracker.data.db.PendingUploadEntity
import com.personalfinance.tracker.ui.LocalFinanceColors
import com.personalfinance.tracker.ui.components.DropdownFilterChip
import com.personalfinance.tracker.ui.components.EmptyHint
import com.personalfinance.tracker.ui.components.FinanceCard
import com.personalfinance.tracker.ui.components.NoticeBanner
import com.personalfinance.tracker.ui.components.NoticeTone
import com.personalfinance.tracker.ui.components.SectionHeader
import com.personalfinance.tracker.ui.components.StatusPill
import kotlinx.coroutines.delay
import java.time.LocalDate
import kotlin.math.roundToInt

@Composable
fun DashboardScreen(
    dashboard: DashboardData?,
    settings: AppSettings,
    syncStatus: SyncStatus,
    pendingTransactions: List<PendingTransactionEntity>,
    pendingUploads: List<PendingUploadEntity>,
    dateFilter: DateFilter,
    onCurrencySelected: (String) -> Unit,
    onAccountSelected: (String?) -> Unit,
    onDateFilterSelected: (DateFilter) -> Unit,
    onSyncNow: () -> Unit,
    onSignIn: () -> Unit,
) {
    var nowMillis by remember { mutableStateOf(System.currentTimeMillis()) }
    var showCustomRangePicker by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) {
        while (true) {
            delay(15_000)
            nowMillis = System.currentTimeMillis()
        }
    }

    val queuedCount = pendingTransactions.count { it.state == PendingState.QUEUED } +
        pendingUploads.count { it.state == PendingState.QUEUED }
    val lastSyncAt = settings.lastSyncAt
    val signedIn = settings.hasValidSession(nowMillis)

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 14.dp, bottom = 28.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        item {
            Column {
                Text(
                    text = "Personal Finance",
                    style = MaterialTheme.typography.labelLarge,
                    color = MaterialTheme.colorScheme.primary,
                    fontWeight = FontWeight.SemiBold,
                )
                Text(
                    text = "Dashboard",
                    style = MaterialTheme.typography.headlineMedium,
                    fontWeight = FontWeight.Bold,
                    color = MaterialTheme.colorScheme.onBackground,
                )
            }
        }

        item {
            SyncStatusCard(
                syncing = syncStatus.syncing,
                lastError = syncStatus.lastError,
                lastSyncAt = lastSyncAt,
                queuedCount = queuedCount,
                nowMillis = nowMillis,
                signedIn = signedIn,
                onSyncNow = onSyncNow,
                onSignIn = onSignIn,
            )
        }

        if (dashboard == null) {
            item {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(vertical = 48.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    CircularProgressIndicator()
                }
            }
        } else {
            item {
                FiltersRow(
                    dashboard = dashboard,
                    dateFilter = dateFilter,
                    onCurrencySelected = onCurrencySelected,
                    onAccountSelected = onAccountSelected,
                    onDateFilterSelected = onDateFilterSelected,
                    onCustomRangeClick = { showCustomRangePicker = true },
                )
            }
            item {
                MetricsGrid(dashboard = dashboard)
            }
            item {
                MonthlyCard(dashboard = dashboard, filterActive = dateFilter != DateFilter.All)
            }
            item {
                CategoriesCard(dashboard = dashboard)
            }
            item {
                RecentCard(dashboard = dashboard, filterActive = dateFilter != DateFilter.All)
            }
        }
    }

    if (showCustomRangePicker) {
        val initialWindow = DateFilters.resolve(dateFilter, LocalDate.now())
        CustomDateRangeDialog(
            initialFrom = initialWindow?.from,
            initialTo = initialWindow?.to,
            onDismiss = { showCustomRangePicker = false },
            onConfirm = { from, to ->
                onDateFilterSelected(DateFilter.Custom(from, to))
                showCustomRangePicker = false
            },
        )
    }
}

@Composable
private fun SyncStatusCard(
    syncing: Boolean,
    lastError: String?,
    lastSyncAt: Long,
    queuedCount: Int,
    nowMillis: Long,
    signedIn: Boolean,
    onSyncNow: () -> Unit,
    onSignIn: () -> Unit,
) {
    val financeColors = LocalFinanceColors.current
    val needsAttention = !signedIn || lastError != null
    FinanceCard {
        Column(modifier = Modifier.padding(14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (syncing) {
                    CircularProgressIndicator(modifier = Modifier.size(22.dp), strokeWidth = 2.dp)
                } else {
                    Icon(
                        imageVector = if (needsAttention) Icons.Rounded.CloudOff else Icons.Rounded.CloudDone,
                        contentDescription = null,
                        tint = if (needsAttention) financeColors.warning else MaterialTheme.colorScheme.primary,
                        modifier = Modifier.size(22.dp),
                    )
                }
                Spacer(Modifier.width(10.dp))
                Column(modifier = Modifier.weight(1f)) {
                    val title = when {
                        syncing -> "Syncing…"
                        !signedIn && lastSyncAt > 0L -> "Synced ${Validation.relativeTime(lastSyncAt, nowMillis)}"
                        !signedIn -> "Signed out"
                        lastError != null -> "Sync paused"
                        lastSyncAt > 0L -> "Synced ${Validation.relativeTime(lastSyncAt, nowMillis)}"
                        else -> "Not synced yet"
                    }
                    Text(
                        text = title,
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                    val detail = when {
                        syncing -> "Talking to the desktop app"
                        !signedIn && queuedCount > 0 -> "$queuedCount waiting · sign in to sync"
                        !signedIn -> "Showing your latest saved copy"
                        lastError != null && queuedCount > 0 -> "$queuedCount waiting · data safe on this phone"
                        lastError != null -> "Your data is safe on this phone"
                        queuedCount > 0 -> "$queuedCount change${if (queuedCount == 1) "" else "s"} waiting to sync"
                        else -> "On-device copy is up to date"
                    }
                    Text(
                        text = detail,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Spacer(Modifier.width(8.dp))
                if (signedIn) {
                    FilledTonalButton(onClick = onSyncNow, enabled = !syncing) {
                        Icon(
                            imageVector = Icons.Rounded.Sync,
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                        )
                        Spacer(Modifier.width(6.dp))
                        Text("Sync")
                    }
                } else {
                    FilledTonalButton(onClick = onSignIn, enabled = !syncing) {
                        Icon(
                            imageVector = Icons.Rounded.Lock,
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                        )
                        Spacer(Modifier.width(6.dp))
                        Text("Sign in")
                    }
                }
            }
            if (!syncing && needsAttention) {
                Spacer(Modifier.height(10.dp))
                NoticeBanner(
                    text = if (!signedIn) {
                        "Sign in to resume syncing. You're viewing the latest copy saved on this phone."
                    } else {
                        lastError.orEmpty()
                    },
                    tone = NoticeTone.Warning,
                )
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun FiltersRow(
    dashboard: DashboardData,
    dateFilter: DateFilter,
    onCurrencySelected: (String) -> Unit,
    onAccountSelected: (String?) -> Unit,
    onDateFilterSelected: (DateFilter) -> Unit,
    onCustomRangeClick: () -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            DropdownFilterChip(
                label = dashboard.currency,
                options = dashboard.currencies.map { it to it },
                onSelect = onCurrencySelected,
            )
            DropdownFilterChip(
                label = dashboard.account?.let { Labels.account(it) } ?: "All accounts",
                options = listOf("" to "All accounts") +
                    dashboard.accounts.map { it to Labels.account(it) },
                onSelect = { value -> onAccountSelected(value.ifBlank { null }) },
            )
        }
        FlowRow(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            FilterChip(
                selected = dateFilter == DateFilter.All,
                onClick = { onDateFilterSelected(DateFilter.All) },
                label = { Text("All dates") },
            )
            DateRangePreset.entries.forEach { preset ->
                FilterChip(
                    selected = dateFilter == DateFilter.Preset(preset),
                    onClick = { onDateFilterSelected(DateFilter.Preset(preset)) },
                    label = { Text(preset.label) },
                )
            }
            FilterChip(
                selected = dateFilter is DateFilter.Custom,
                onClick = onCustomRangeClick,
                label = { Text("Custom range") },
                leadingIcon = {
                    Icon(
                        imageVector = Icons.Rounded.CalendarMonth,
                        contentDescription = null,
                        modifier = Modifier.size(16.dp),
                    )
                },
            )
        }
        val activeWindow = DateFilters.resolve(dateFilter, LocalDate.now())
        if (activeWindow != null) {
            Text(
                text = "Showing ${DateLabels.range(activeWindow)}",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun CustomDateRangeDialog(
    initialFrom: LocalDate?,
    initialTo: LocalDate?,
    onDismiss: () -> Unit,
    onConfirm: (LocalDate, LocalDate) -> Unit,
) {
    val state = rememberDateRangePickerState(
        initialSelectedStartDateMillis = initialFrom?.let(DateFilters::toUtcMillis),
        initialSelectedEndDateMillis = initialTo?.let(DateFilters::toUtcMillis),
    )
    DatePickerDialog(
        onDismissRequest = onDismiss,
        confirmButton = {
            TextButton(
                enabled = state.selectedStartDateMillis != null && state.selectedEndDateMillis != null,
                onClick = {
                    val start = state.selectedStartDateMillis
                    val end = state.selectedEndDateMillis
                    if (start != null && end != null) {
                        onConfirm(DateFilters.fromUtcMillis(start), DateFilters.fromUtcMillis(end))
                    }
                },
            ) {
                Text("Apply")
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text("Cancel")
            }
        },
    ) {
        DateRangePicker(
            state = state,
            modifier = Modifier.weight(1f),
            showModeToggle = false,
        )
    }
}

@Composable
private fun MetricsGrid(dashboard: DashboardData) {
    val financeColors = LocalFinanceColors.current
    val currency = dashboard.currency
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            MetricCard(
                label = "Income",
                value = MoneyFormat.format(dashboard.income, currency),
                accent = financeColors.income,
                modifier = Modifier.weight(1f),
            )
            MetricCard(
                label = "Expenses",
                value = MoneyFormat.format(dashboard.expenses, currency),
                accent = financeColors.expense,
                modifier = Modifier.weight(1f),
            )
        }
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            MetricCard(
                label = "Net",
                value = MoneyFormat.formatSigned(dashboard.net, currency),
                accent = if (dashboard.net >= 0.0) financeColors.income else financeColors.expense,
                modifier = Modifier.weight(1f),
            )
            MetricCard(
                label = "Transactions",
                value = dashboard.transactionCount.toString(),
                accent = MaterialTheme.colorScheme.secondary,
                modifier = Modifier.weight(1f),
            )
        }
    }
}

@Composable
private fun MetricCard(
    label: String,
    value: String,
    accent: Color,
    modifier: Modifier = Modifier,
) {
    FinanceCard(modifier = modifier) {
        Column(modifier = Modifier.padding(14.dp)) {
            Text(
                text = label,
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Spacer(Modifier.height(4.dp))
            Text(
                text = value,
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold,
                color = accent,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@Composable
private fun MonthlyCard(dashboard: DashboardData, filterActive: Boolean) {
    val financeColors = LocalFinanceColors.current
    FinanceCard {
        Column(modifier = Modifier.padding(16.dp)) {
            SectionHeader(
                title = "Monthly cash flow",
                trailing = if (dashboard.monthly.isEmpty()) null else "${dashboard.monthly.size} month${if (dashboard.monthly.size == 1) "" else "s"}",
            )
            if (dashboard.monthly.isEmpty()) {
                EmptyHint(
                    if (filterActive) {
                        "No monthly activity in this date range."
                    } else {
                        "No monthly activity yet. Add a transaction or upload a statement to get started."
                    },
                )
            } else {
                Spacer(Modifier.height(10.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                    LegendDot(label = "Income", color = financeColors.income)
                    LegendDot(label = "Expenses", color = financeColors.expense)
                }
                Spacer(Modifier.height(14.dp))
                MonthlyBars(
                    monthly = dashboard.monthly,
                    incomeColor = financeColors.income,
                    expenseColor = financeColors.expense,
                )
            }
        }
    }
}

@Composable
private fun LegendDot(label: String, color: Color) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Box(
            modifier = Modifier
                .size(9.dp)
                .clip(CircleShape)
                .background(color),
        )
        Spacer(Modifier.width(6.dp))
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@Composable
private fun MonthlyBars(
    monthly: List<MonthlyPoint>,
    incomeColor: Color,
    expenseColor: Color,
) {
    val maxValue = monthly.maxOf { maxOf(it.income, it.expenses) }.coerceAtLeast(1.0)
    val barWidth = if (monthly.size > 8) 7.dp else 10.dp
    val chartHeight = 124.dp
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        monthly.forEach { point ->
            Column(
                modifier = Modifier.weight(1f),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Row(
                    modifier = Modifier.height(chartHeight),
                    verticalAlignment = Alignment.Bottom,
                    horizontalArrangement = Arrangement.spacedBy(2.dp, Alignment.CenterHorizontally),
                ) {
                    MonthlyBar(value = point.income, maxValue = maxValue, color = incomeColor, width = barWidth, maxHeight = chartHeight)
                    MonthlyBar(value = point.expenses, maxValue = maxValue, color = expenseColor, width = barWidth, maxHeight = chartHeight)
                }
                Spacer(Modifier.height(6.dp))
                Text(
                    text = point.label,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    textAlign = TextAlign.Center,
                )
            }
        }
    }
}

@Composable
private fun MonthlyBar(value: Double, maxValue: Double, color: Color, width: Dp, maxHeight: Dp) {
    if (value <= 0.0) {
        Spacer(modifier = Modifier.width(width))
        return
    }
    val fraction = (value / maxValue).toFloat().coerceIn(0.04f, 1f)
    Box(
        modifier = Modifier
            .width(width)
            .height(maxHeight * fraction)
            .clip(RoundedCornerShape(topStart = 4.dp, topEnd = 4.dp))
            .background(color),
    )
}

@Composable
private fun CategoriesCard(dashboard: DashboardData) {
    val financeColors = LocalFinanceColors.current
    FinanceCard {
        Column(modifier = Modifier.padding(16.dp)) {
            SectionHeader(
                title = "Top spending categories",
                trailing = if (dashboard.categories.isEmpty()) null else "${dashboard.categories.size} shown",
            )
            if (dashboard.categories.isEmpty()) {
                EmptyHint("No expenses match this filter yet.")
            } else {
                dashboard.categories.forEachIndexed { index, item ->
                    if (index > 0) Spacer(Modifier.height(12.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            text = DateLabels.categoryLabel(item.categoryId),
                            style = MaterialTheme.typography.bodyMedium,
                            fontWeight = FontWeight.Medium,
                            color = MaterialTheme.colorScheme.onSurface,
                            modifier = Modifier.weight(1f),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Spacer(Modifier.width(10.dp))
                        Column(horizontalAlignment = Alignment.End) {
                            Text(
                                text = MoneyFormat.format(item.amount, dashboard.currency),
                                style = MaterialTheme.typography.bodyMedium,
                                fontWeight = FontWeight.SemiBold,
                                color = MaterialTheme.colorScheme.onSurface,
                            )
                            Text(
                                text = "${item.count} txn${if (item.count == 1) "" else "s"} · ${(item.share * 100.0).roundToInt()}%",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    Spacer(Modifier.height(6.dp))
                    LinearProgressIndicator(
                        progress = { item.share.toFloat().coerceIn(0f, 1f) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(6.dp)
                            .clip(RoundedCornerShape(3.dp)),
                        color = financeColors.expense,
                        trackColor = MaterialTheme.colorScheme.surfaceVariant,
                    )
                }
            }
        }
    }
}

@Composable
private fun RecentCard(dashboard: DashboardData, filterActive: Boolean) {
    FinanceCard {
        Column(modifier = Modifier.padding(16.dp)) {
            SectionHeader(
                title = "Recent transactions",
                trailing = if (dashboard.recent.isEmpty()) null else "${dashboard.recent.size}",
            )
            if (dashboard.recent.isEmpty()) {
                EmptyHint(
                    if (filterActive) {
                        "No transactions in this date range."
                    } else {
                        "No transactions yet. Add one on the Add tab or upload a statement from the Upload tab."
                    },
                )
            } else {
                dashboard.recent.forEachIndexed { index, tx ->
                    if (index > 0) {
                        HorizontalDivider(
                            modifier = Modifier.padding(vertical = 2.dp),
                            color = MaterialTheme.colorScheme.outlineVariant,
                        )
                    }
                    TransactionRow(transaction = tx)
                }
            }
        }
    }
}

@Composable
private fun TransactionRow(transaction: Transaction) {
    val financeColors = LocalFinanceColors.current
    val amountColor = if (transaction.isIncome) financeColors.income else financeColors.expense
    Column(modifier = Modifier.fillMaxWidth().padding(vertical = 10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(
                modifier = Modifier
                    .size(36.dp)
                    .clip(CircleShape)
                    .background(amountColor.copy(alpha = 0.14f)),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    imageVector = if (transaction.isIncome) Icons.Rounded.TrendingUp else Icons.Rounded.TrendingDown,
                    contentDescription = null,
                    tint = amountColor,
                    modifier = Modifier.size(18.dp),
                )
            }
            Spacer(Modifier.width(10.dp))
            Column(modifier = Modifier.weight(1f)) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Text(
                        text = transaction.description,
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.Medium,
                        color = MaterialTheme.colorScheme.onSurface,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false),
                    )
                    if (transaction.pending) {
                        val pendingColor = when (transaction.pendingState) {
                            PendingState.FAILED -> MaterialTheme.colorScheme.error
                            PendingState.SENT -> MaterialTheme.colorScheme.secondary
                            else -> financeColors.warning
                        }
                        StatusPill(
                            text = when (transaction.pendingState) {
                                PendingState.FAILED -> "Failed"
                                PendingState.SENT -> "Sent"
                                else -> "Waiting"
                            },
                            color = pendingColor,
                        )
                    }
                }
                Spacer(Modifier.height(2.dp))
                Text(
                    text = "${DateLabels.format(transaction.date)} · ${Labels.account(transaction.accountId)} · ${DateLabels.categoryLabel(transaction.categoryId)}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                if (!transaction.pendingError.isNullOrBlank()) {
                    Spacer(Modifier.height(2.dp))
                    Text(
                        text = transaction.pendingError,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.error,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            Spacer(Modifier.width(8.dp))
            Text(
                text = MoneyFormat.formatSigned(transaction.signedAmount, transaction.currency),
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.SemiBold,
                color = amountColor,
                maxLines = 1,
            )
        }
    }
}
