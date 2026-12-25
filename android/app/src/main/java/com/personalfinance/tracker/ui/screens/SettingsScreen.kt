package com.personalfinance.tracker.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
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
import androidx.compose.material.icons.rounded.DeleteForever
import androidx.compose.material.icons.rounded.Sync
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.personalfinance.tracker.BuildConfig
import com.personalfinance.tracker.core.Validation
import com.personalfinance.tracker.data.AppSettings
import com.personalfinance.tracker.data.SyncStatus
import com.personalfinance.tracker.ui.components.FinanceCard
import com.personalfinance.tracker.ui.components.NoticeBanner
import com.personalfinance.tracker.ui.components.NoticeTone
import com.personalfinance.tracker.ui.components.SectionHeader
import kotlinx.coroutines.delay
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

@Composable
fun SettingsScreen(
    settings: AppSettings,
    syncStatus: SyncStatus,
    onSyncNow: () -> Unit,
    onSignInAgain: () -> Unit,
    onEraseLocalData: () -> Unit,
) {
    var nowMillis by remember { mutableStateOf(System.currentTimeMillis()) }
    LaunchedEffect(Unit) {
        while (true) {
            delay(15_000)
            nowMillis = System.currentTimeMillis()
        }
    }
    var showEraseDialog by remember { mutableStateOf(false) }
    val signedIn = settings.token.isNotBlank()

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(start = 16.dp, end = 16.dp, top = 14.dp, bottom = 28.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Column {
            Text(
                text = "Connection & storage",
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.primary,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                text = "Settings",
                style = MaterialTheme.typography.headlineMedium,
                fontWeight = FontWeight.Bold,
                color = MaterialTheme.colorScheme.onBackground,
            )
        }

        FinanceCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp)) {
                SectionHeader(
                    title = "Desktop connection",
                    trailing = when {
                        syncStatus.syncing -> "Syncing…"
                        signedIn -> "Signed in"
                        else -> "Signed out"
                    },
                )
                Spacer(Modifier.height(8.dp))
                InfoRow(label = "Server", value = settings.serverUrl.ifBlank { "Not set" })
                InfoRow(label = "Household", value = settings.householdId.ifBlank { "home" })
                InfoRow(
                    label = "Session",
                    value = if (signedIn) {
                        "Expires ${formatExpiry(settings.tokenExpiresAt)}"
                    } else {
                        "Signed out — enter your PIN"
                    },
                    valueColor = if (signedIn) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.error,
                )
                InfoRow(
                    label = "Last synced",
                    value = if (settings.lastSyncAt > 0L) {
                        Validation.relativeTime(settings.lastSyncAt, nowMillis)
                    } else {
                        "Never"
                    },
                )
                InfoRow(label = "Currency", value = settings.defaultCurrency.ifBlank { "AUD" })

                if (!syncStatus.lastError.isNullOrBlank() && !syncStatus.syncing) {
                    Spacer(Modifier.height(8.dp))
                    NoticeBanner(text = syncStatus.lastError, tone = NoticeTone.Warning)
                }

                Spacer(Modifier.height(14.dp))
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Button(
                        onClick = onSyncNow,
                        enabled = !syncStatus.syncing && signedIn,
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(12.dp),
                    ) {
                        Icon(
                            imageVector = Icons.Rounded.Sync,
                            contentDescription = null,
                            modifier = Modifier.size(18.dp),
                        )
                        Spacer(Modifier.width(6.dp))
                        Text("Sync now")
                    }
                    OutlinedButton(
                        onClick = onSignInAgain,
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(12.dp),
                    ) {
                        Text("Sign in again")
                    }
                }
            }
        }

        FinanceCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp)) {
                SectionHeader(title = "Local data")
                Spacer(Modifier.height(8.dp))
                Text(
                    text = "Transactions, pending changes and saved statement files live in this app's private storage on this phone. The desktop tracker stays the source of truth for imports, category rules and reporting.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.height(12.dp))
                OutlinedButton(
                    onClick = { showEraseDialog = true },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                    colors = ButtonDefaults.outlinedButtonColors(
                        contentColor = MaterialTheme.colorScheme.error,
                    ),
                ) {
                    Icon(
                        imageVector = Icons.Rounded.DeleteForever,
                        contentDescription = null,
                        modifier = Modifier.size(18.dp),
                    )
                    Spacer(Modifier.width(6.dp))
                    Text("Disconnect & erase local data")
                }
                Spacer(Modifier.height(8.dp))
                Text(
                    text = "This erases the phone's copy and any unsynced changes. It does not touch your desktop tracker.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }

        FinanceCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp)) {
                SectionHeader(title = "How sync works")
                Spacer(Modifier.height(8.dp))
                Bullet("New transactions and statement uploads are saved on the phone first, then sent automatically when the desktop app is reachable.")
                Bullet("The desktop watcher imports them within about 10 seconds, and the app then pulls a fresh snapshot.")
                Bullet("A full sync also runs when you open the app, when you tap Sync, and every 15 minutes in the background while online.")
                Bullet("Your PIN is never stored. The session token is kept in app-private storage and cleared when you sign in again or disconnect.")
            }
        }

        Text(
            text = "Personal Finance for Android · v${BuildConfig.VERSION_NAME} · API v1",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            textAlign = TextAlign.Center,
            modifier = Modifier
                .fillMaxWidth()
                .padding(top = 4.dp),
        )
    }

    if (showEraseDialog) {
        AlertDialog(
            onDismissRequest = { showEraseDialog = false },
            icon = {
                Icon(
                    imageVector = Icons.Rounded.DeleteForever,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.error,
                )
            },
            title = { Text("Erase local data?") },
            text = {
                Text(
                    "This removes the copy of your transactions, pending changes and saved files on this phone, and signs you out. Your desktop tracker and its data are not changed.",
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        showEraseDialog = false
                        onEraseLocalData()
                    },
                    colors = ButtonDefaults.textButtonColors(
                        contentColor = MaterialTheme.colorScheme.error,
                    ),
                ) {
                    Text("Erase & disconnect")
                }
            },
            dismissButton = {
                TextButton(onClick = { showEraseDialog = false }) {
                    Text("Cancel")
                }
            },
        )
    }
}

@Composable
private fun InfoRow(label: String, value: String, valueColor: Color = MaterialTheme.colorScheme.onSurface) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 5.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.width(92.dp),
        )
        Text(
            text = value,
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.Medium,
            color = valueColor,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
    }
}

@Composable
private fun Bullet(text: String) {
    Row(modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
        Text(
            text = "•",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.primary,
            fontWeight = FontWeight.Bold,
            modifier = Modifier.width(14.dp),
        )
        Text(
            text = text,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.weight(1f),
        )
    }
}

private fun formatExpiry(epochMillis: Long): String {
    if (epochMillis <= 0L) return "unknown"
    return try {
        Instant.ofEpochMilli(epochMillis)
            .atZone(ZoneId.systemDefault())
            .format(DateTimeFormatter.ofPattern("d MMM yyyy"))
    } catch (exc: Exception) {
        "unknown"
    }
}
