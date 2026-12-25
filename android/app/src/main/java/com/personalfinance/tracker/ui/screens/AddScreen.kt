package com.personalfinance.tracker.ui.screens

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.CalendarMonth
import androidx.compose.material.icons.rounded.DeleteOutline
import androidx.compose.material3.Button
import androidx.compose.material3.DatePicker
import androidx.compose.material3.DatePickerDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberDatePickerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.personalfinance.tracker.core.DashboardData
import com.personalfinance.tracker.core.DateLabels
import com.personalfinance.tracker.core.Labels
import com.personalfinance.tracker.core.MoneyFormat
import com.personalfinance.tracker.core.Validation
import com.personalfinance.tracker.data.db.PendingState
import com.personalfinance.tracker.data.db.PendingTransactionEntity
import com.personalfinance.tracker.ui.LocalFinanceColors
import com.personalfinance.tracker.ui.components.FinanceCard
import com.personalfinance.tracker.ui.components.SectionHeader
import com.personalfinance.tracker.ui.components.StatusPill
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AddScreen(
    dashboard: DashboardData?,
    defaultAccount: String,
    pendingTransactions: List<PendingTransactionEntity>,
    onQueue: (
        type: String,
        amount: Double,
        date: String,
        description: String,
        account: String,
        category: String,
        counterparty: String,
    ) -> Unit,
    onDiscard: (PendingTransactionEntity) -> Unit,
) {
    val financeColors = LocalFinanceColors.current
    val currency = dashboard?.currency?.ifBlank { "AUD" } ?: "AUD"

    var type by rememberSaveable { mutableStateOf("expense") }
    var amountText by rememberSaveable { mutableStateOf("") }
    var description by rememberSaveable { mutableStateOf("") }
    var account by rememberSaveable { mutableStateOf(defaultAccount) }
    var category by rememberSaveable { mutableStateOf("") }
    var counterparty by rememberSaveable { mutableStateOf("") }
    var date by rememberSaveable { mutableStateOf(LocalDate.now().toString()) }
    var submitted by rememberSaveable { mutableStateOf(false) }
    var showDatePicker by remember { mutableStateOf(false) }

    LaunchedEffect(defaultAccount) {
        if (defaultAccount.isNotBlank()) account = defaultAccount
    }

    val amount = Validation.parseAmount(amountText)
    val accountError = when {
        submitted && Validation.slugifyAccount(account).isBlank() -> "Enter an account name."
        account.isNotBlank() && Validation.slugifyAccount(account).isBlank() -> "Use at least one letter or number."
        else -> null
    }
    val amountError = when {
        amountText.isNotBlank() && amount == null -> "Enter an amount like 12.50."
        submitted && amount == null -> "Enter an amount greater than 0."
        else -> null
    }
    val descriptionError = if (submitted && description.isBlank()) "Enter a description." else null

    fun submit() {
        submitted = true
        val parsedAmount = Validation.parseAmount(amountText)
        val valid = parsedAmount != null &&
            Validation.isValidIsoDate(date) &&
            description.isNotBlank() &&
            Validation.slugifyAccount(account).isNotBlank()
        if (!valid) return
        onQueue(type, parsedAmount!!, date, description, account, category, counterparty)
        amountText = ""
        description = ""
        category = ""
        counterparty = ""
        submitted = false
    }

    val accountSuggestions = dashboard?.accounts.orEmpty()
    val categorySuggestions = dashboard?.categories
        .orEmpty()
        .map { it.categoryId }
        .filter { it.isNotBlank() && it != "uncategorized" }
        .distinct()
        .take(8)

    Column(
        modifier = Modifier
            .fillMaxSize()
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(start = 16.dp, end = 16.dp, top = 14.dp, bottom = 28.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Column {
            Text(
                text = "Quick entry",
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.primary,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                text = "Add transaction",
                style = MaterialTheme.typography.headlineMedium,
                fontWeight = FontWeight.Bold,
                color = MaterialTheme.colorScheme.onBackground,
            )
        }

        FinanceCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    FilterChip(
                        selected = type == "expense",
                        onClick = { type = "expense" },
                        label = { Text("Expense") },
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(12.dp),
                    )
                    FilterChip(
                        selected = type == "income",
                        onClick = { type = "income" },
                        label = { Text("Income") },
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(12.dp),
                    )
                }

                OutlinedTextField(
                    value = amountText,
                    onValueChange = { raw ->
                        amountText = raw.filter { it.isDigit() || it == '.' || it == ',' }.take(12)
                    },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("Amount") },
                    prefix = { Text(currency) },
                    placeholder = { Text("0.00") },
                    isError = amountError != null,
                    supportingText = amountError?.let { message -> { Text(message) } },
                    keyboardOptions = KeyboardOptions(
                        keyboardType = KeyboardType.Decimal,
                        imeAction = ImeAction.Next,
                    ),
                    shape = RoundedCornerShape(14.dp),
                )

                OutlinedTextField(
                    value = description,
                    onValueChange = { description = it.take(200) },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("Description") },
                    placeholder = { Text("e.g. Woolworths Metro") },
                    isError = descriptionError != null,
                    supportingText = descriptionError?.let { message -> { Text(message) } },
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next),
                    shape = RoundedCornerShape(14.dp),
                )

                OutlinedTextField(
                    value = account,
                    onValueChange = { account = it.take(60) },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("Account") },
                    placeholder = { Text("e.g. Everyday") },
                    isError = accountError != null,
                    supportingText = accountError?.let { message -> { Text(message) } },
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next),
                    shape = RoundedCornerShape(14.dp),
                )
                if (accountSuggestions.isNotEmpty()) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        accountSuggestions.forEach { id ->
                            FilterChip(
                                selected = Validation.slugifyAccount(account) == id,
                                onClick = { account = Labels.account(id) },
                                label = { Text(Labels.account(id)) },
                            )
                        }
                    }
                }

                OutlinedTextField(
                    value = DateLabels.format(date),
                    onValueChange = {},
                    modifier = Modifier.fillMaxWidth(),
                    readOnly = true,
                    singleLine = true,
                    label = { Text("Date") },
                    trailingIcon = {
                        IconButton(onClick = { showDatePicker = true }) {
                            Icon(
                                imageVector = Icons.Rounded.CalendarMonth,
                                contentDescription = "Choose date",
                            )
                        }
                    },
                    shape = RoundedCornerShape(14.dp),
                )

                OutlinedTextField(
                    value = category,
                    onValueChange = { category = it.take(60) },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("Category (optional)") },
                    placeholder = { Text("Auto-categorized if left blank") },
                    supportingText = {
                        Text("Leave blank to let the desktop rules pick a category from the description.")
                    },
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next),
                    shape = RoundedCornerShape(14.dp),
                )
                if (categorySuggestions.isNotEmpty()) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        categorySuggestions.forEach { id ->
                            val selected = Validation.slugifyCategory(category) == id
                            FilterChip(
                                selected = selected,
                                onClick = { category = if (selected) "" else id },
                                label = { Text(DateLabels.categoryLabel(id)) },
                            )
                        }
                    }
                }

                OutlinedTextField(
                    value = counterparty,
                    onValueChange = { counterparty = it.take(120) },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("Counterparty (optional)") },
                    placeholder = { Text("e.g. Woolworths") },
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                    keyboardActions = KeyboardActions(onDone = { submit() }),
                    shape = RoundedCornerShape(14.dp),
                )

                Spacer(Modifier.height(2.dp))
                Button(
                    onClick = { submit() },
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(52.dp),
                    shape = RoundedCornerShape(14.dp),
                ) {
                    Text(if (type == "expense") "Add expense" else "Add income")
                }
                Text(
                    text = "Saved on this phone straight away and synced to the desktop app when it's reachable. Amounts are recorded in $currency.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }

        if (pendingTransactions.isNotEmpty()) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                SectionHeader(
                    title = "Waiting to sync",
                    trailing = "${pendingTransactions.size}",
                )
                pendingTransactions.forEach { item ->
                    PendingTransactionCard(item = item, onDiscard = onDiscard)
                }
            }
        }
    }

    if (showDatePicker) {
        val initialMillis = remember(date) {
            runCatching {
                LocalDate.parse(date).atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli()
            }.getOrNull()
        }
        val datePickerState = rememberDatePickerState(initialSelectedDateMillis = initialMillis)
        DatePickerDialog(
            onDismissRequest = { showDatePicker = false },
            confirmButton = {
                TextButton(
                    onClick = {
                        datePickerState.selectedDateMillis?.let { millis ->
                            date = Instant.ofEpochMilli(millis).atZone(ZoneOffset.UTC).toLocalDate().toString()
                        }
                        showDatePicker = false
                    },
                ) {
                    Text("OK")
                }
            },
            dismissButton = {
                TextButton(onClick = { showDatePicker = false }) {
                    Text("Cancel")
                }
            },
        ) {
            DatePicker(state = datePickerState, showModeToggle = false)
        }
    }
}

@Composable
private fun PendingTransactionCard(
    item: PendingTransactionEntity,
    onDiscard: (PendingTransactionEntity) -> Unit,
) {
    val financeColors = LocalFinanceColors.current
    val isIncome = item.transactionType == "income"
    val accent = if (isIncome) financeColors.income else financeColors.expense

    FinanceCard(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.fillMaxWidth().padding(14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = item.description,
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.Medium,
                        color = MaterialTheme.colorScheme.onSurface,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Spacer(Modifier.height(2.dp))
                    val details = buildString {
                        append(DateLabels.format(item.date))
                        append(" · ")
                        append(Labels.account(item.accountId))
                        item.categoryInput?.takeIf { it.isNotBlank() }?.let {
                            append(" · ")
                            append(DateLabels.categoryLabel(it))
                        }
                    }
                    Text(
                        text = details,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                Spacer(Modifier.width(8.dp))
                Text(
                    text = MoneyFormat.formatSigned(if (isIncome) item.amount else -item.amount, item.currency),
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.SemiBold,
                    color = accent,
                    maxLines = 1,
                )
            }
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                val label = when (item.state) {
                    PendingState.SENT -> "Sent — waiting for desktop"
                    PendingState.FAILED -> "Not accepted by desktop"
                    else -> "Waiting to sync"
                }
                val color = when (item.state) {
                    PendingState.SENT -> MaterialTheme.colorScheme.secondary
                    PendingState.FAILED -> MaterialTheme.colorScheme.error
                    else -> financeColors.warning
                }
                StatusPill(text = label, color = color)
                Spacer(Modifier.weight(1f))
                if (item.state != PendingState.SENT) {
                    TextButton(
                        onClick = { onDiscard(item) },
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                    ) {
                        Icon(
                            imageVector = Icons.Rounded.DeleteOutline,
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                        )
                        Spacer(Modifier.width(4.dp))
                        Text(if (item.state == PendingState.FAILED) "Discard" else "Cancel")
                    }
                }
            }
            if (!item.error.isNullOrBlank()) {
                Spacer(Modifier.height(4.dp))
                Text(
                    text = item.error,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    maxLines = 3,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}
