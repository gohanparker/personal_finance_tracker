package com.personalfinance.tracker.ui.screens

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.DeleteOutline
import androidx.compose.material.icons.rounded.Description
import androidx.compose.material.icons.rounded.UploadFile
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.personalfinance.tracker.core.ImportRecord
import com.personalfinance.tracker.core.Labels
import com.personalfinance.tracker.core.Validation
import com.personalfinance.tracker.data.db.PendingState
import com.personalfinance.tracker.data.db.PendingUploadEntity
import com.personalfinance.tracker.ui.LocalFinanceColors
import com.personalfinance.tracker.ui.components.EmptyHint
import com.personalfinance.tracker.ui.components.FinanceCard
import com.personalfinance.tracker.ui.components.NoticeBanner
import com.personalfinance.tracker.ui.components.NoticeTone
import com.personalfinance.tracker.ui.components.SectionHeader
import com.personalfinance.tracker.ui.components.StatusPill

@Composable
fun UploadScreen(
    importing: Boolean,
    defaultAccount: String,
    accounts: List<String>,
    uploads: List<PendingUploadEntity>,
    imports: List<ImportRecord>,
    onUpload: (Uri, String) -> Unit,
    onDiscardUpload: (PendingUploadEntity) -> Unit,
) {
    var account by rememberSaveable { mutableStateOf(defaultAccount) }
    var touched by rememberSaveable { mutableStateOf(false) }
    var pickerError by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(defaultAccount) {
        if (defaultAccount.isNotBlank()) account = defaultAccount
    }

    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) {
            pickerError = null
            onUpload(uri, account)
        }
    }

    val accountError = when {
        touched && Validation.slugifyAccount(account).isBlank() -> "Enter an account name."
        account.isNotBlank() && Validation.slugifyAccount(account).isBlank() -> "Use at least one letter or number."
        else -> null
    }

    fun pickFile() {
        touched = true
        if (Validation.slugifyAccount(account).isBlank()) return
        try {
            picker.launch(arrayOf("*/*"))
        } catch (exc: Exception) {
            pickerError = "No file picker is available on this phone."
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(start = 16.dp, end = 16.dp, top = 14.dp, bottom = 28.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Column {
            Text(
                text = "Statements",
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.primary,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                text = "Upload statement",
                style = MaterialTheme.typography.headlineMedium,
                fontWeight = FontWeight.Bold,
                color = MaterialTheme.colorScheme.onBackground,
            )
        }

        FinanceCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(
                    text = "Send a CSV or PDF statement from this phone to your desktop accounts folder. The desktop watcher imports it automatically, usually within about 10 seconds.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )

                OutlinedTextField(
                    value = account,
                    onValueChange = {
                        account = it.take(60)
                        touched = true
                        pickerError = null
                    },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    enabled = !importing,
                    label = { Text("Account") },
                    placeholder = { Text("e.g. Everyday") },
                    isError = accountError != null,
                    supportingText = accountError?.let { message -> { Text(message) } },
                    shape = RoundedCornerShape(14.dp),
                )

                if (accounts.isNotEmpty()) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        accounts.forEach { id ->
                            FilterChip(
                                selected = Validation.slugifyAccount(account) == id,
                                onClick = {
                                    account = Labels.account(id)
                                    touched = true
                                    pickerError = null
                                },
                                enabled = !importing,
                                label = { Text(Labels.account(id)) },
                            )
                        }
                    }
                }

                val errorMessage = pickerError
                if (!errorMessage.isNullOrBlank()) {
                    NoticeBanner(text = errorMessage, tone = NoticeTone.Error)
                }

                Button(
                    onClick = { pickFile() },
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(52.dp),
                    enabled = !importing,
                    shape = RoundedCornerShape(14.dp),
                ) {
                    if (importing) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(18.dp),
                            strokeWidth = 2.dp,
                            color = MaterialTheme.colorScheme.onPrimary,
                        )
                        Spacer(Modifier.width(10.dp))
                        Text("Saving file…")
                    } else {
                        Icon(
                            imageVector = Icons.Rounded.UploadFile,
                            contentDescription = null,
                            modifier = Modifier.size(20.dp),
                        )
                        Spacer(Modifier.width(8.dp))
                        Text("Choose CSV or PDF")
                    }
                }

                Text(
                    text = "CSV or PDF, up to 25 MB. The file is copied onto this phone first, so you can pick it even when the desktop app isn't reachable. Names are made safe automatically; originals are never overwritten on the desktop.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }

        if (uploads.isNotEmpty()) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                SectionHeader(
                    title = "Waiting to upload",
                    trailing = "${uploads.size}",
                )
                uploads.forEach { item -> PendingUploadCard(item = item, onDiscard = onDiscardUpload) }
            }
        }

        FinanceCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp)) {
                SectionHeader(
                    title = "Recent desktop imports",
                    trailing = if (imports.isEmpty()) null else "${imports.size}",
                )
                if (imports.isEmpty()) {
                    EmptyHint("No statements imported on the desktop yet. Uploads you send from this phone will show up here after the next sync.")
                } else {
                    imports.forEachIndexed { index, record ->
                        if (index > 0) {
                            HorizontalDivider(
                                modifier = Modifier.padding(vertical = 8.dp),
                                color = MaterialTheme.colorScheme.outlineVariant,
                            )
                        }
                        ImportRow(record = record)
                    }
                }
            }
        }
    }
}

@Composable
private fun PendingUploadCard(
    item: PendingUploadEntity,
    onDiscard: (PendingUploadEntity) -> Unit,
) {
    val financeColors = LocalFinanceColors.current
    FinanceCard(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.fillMaxWidth().padding(14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(
                    imageVector = Icons.Rounded.Description,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(22.dp),
                )
                Spacer(Modifier.width(10.dp))
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = item.fileName,
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.Medium,
                        color = MaterialTheme.colorScheme.onSurface,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        text = "${Labels.account(item.accountId)} · ${Validation.formatBytes(item.sizeBytes)}",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                    )
                }
            }
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                val failed = item.state == PendingState.FAILED
                StatusPill(
                    text = if (failed) "Not accepted by desktop" else "Waiting to upload",
                    color = if (failed) MaterialTheme.colorScheme.error else financeColors.warning,
                )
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
                        Text(if (failed) "Discard" else "Cancel")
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

@Composable
private fun ImportRow(record: ImportRecord) {
    val financeColors = LocalFinanceColors.current
    val normalized = record.status.trim().lowercase()
    val (label, color) = when (normalized) {
        "processed" -> "Processed" to financeColors.income
        "needs_review" -> "Needs review" to financeColors.warning
        "duplicate" -> "Duplicate" to MaterialTheme.colorScheme.secondary
        "error", "failed" -> "Failed" to MaterialTheme.colorScheme.error
        else -> record.status.replace('_', ' ').replaceFirstChar { it.uppercase() } to MaterialTheme.colorScheme.onSurfaceVariant
    }
    Column(modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(
                imageVector = Icons.Rounded.Description,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.size(20.dp),
            )
            Spacer(Modifier.width(10.dp))
            Text(
                text = record.fileName,
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.Medium,
                color = MaterialTheme.colorScheme.onSurface,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            Spacer(Modifier.width(8.dp))
            StatusPill(text = label, color = color)
        }
        Spacer(Modifier.height(3.dp))
        val meta = buildString {
            if (record.transactionCount > 0) {
                append(record.transactionCount)
                append(if (record.transactionCount == 1) " transaction" else " transactions")
            }
            record.syncedAt?.takeIf { it.isNotBlank() }?.let { raw ->
                if (isNotEmpty()) append(" · ")
                append(formatTimestamp(raw))
            }
        }
        if (meta.isNotBlank()) {
            Text(
                text = meta,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(start = 30.dp),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        if (!record.errorMessage.isNullOrBlank()) {
            Text(
                text = record.errorMessage,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.padding(start = 30.dp, top = 2.dp),
                maxLines = 3,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

private fun formatTimestamp(raw: String): String {
    val normalized = raw.trim().replace('T', ' ')
    return if (normalized.length >= 16) normalized.take(16) else normalized
}
