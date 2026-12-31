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
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.DeleteForever
import androidx.compose.material.icons.rounded.Router
import androidx.compose.material.icons.rounded.Sync
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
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
    onSignIn: () -> Unit,
    onUpdateServerUrl: (String) -> Unit,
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
    var showAddressDialog by remember { mutableStateOf(false) }
    var addressInput by remember { mutableStateOf("") }
    var addressError by remember { mutableStateOf<String?>(null) }
    val signedIn = settings.hasValidSession(nowMillis)
    val connectionBanner = when {
        syncStatus.syncing -> null
        settings.serverUrl.isBlank() ->
            "No desktop address set. Use Edit desktop address to reconnect; cached data stays on this phone."
        !signedIn ->
            "Sign in to resume syncing. Your latest synced data is still available in the app."
        !syncStatus.lastError.isNullOrBlank() -> syncStatus.lastError
        else -> null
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
                        settings.serverUrl.isBlank() -> "Not connected"
                        else -> "Signed out · cached"
                    },
                )
                Spacer(Modifier.height(8.dp))
                InfoRow(label = "Account", value = settings.username.ifBlank { "Not set" })
                InfoRow(label = "Desktop address", value = settings.serverUrl.ifBlank { "Not set" })
                InfoRow(label = "Household", value = settings.householdId.ifBlank { "home" })
                InfoRow(
                    label = "Session",
                    value = when {
                        signedIn -> "Expires ${formatExpiry(settings.tokenExpiresAt)}"
                        settings.serverUrl.isBlank() -> "Not connected"
                        else -> "Signed out — cached data only"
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

                Spacer(Modifier.height(6.dp))
                OutlinedButton(
                    onClick = {
                        addressInput = settings.serverUrl
                        addressError = null
                        showAddressDialog = true
                    },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                ) {
                    Icon(
                        imageVector = Icons.Rounded.Router,
                        contentDescription = null,
                        modifier = Modifier.size(18.dp),
                    )
                    Spacer(Modifier.width(6.dp))
                    Text("Edit desktop address")
                }

                if (connectionBanner != null) {
                    Spacer(Modifier.height(8.dp))
                    NoticeBanner(text = connectionBanner, tone = NoticeTone.Warning)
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
                        onClick = onSignIn,
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(12.dp),
                    ) {
                        Text(if (signedIn) "Sign in again" else "Sign in")
                    }
                }
            }
        }

        FinanceCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp)) {
                SectionHeader(title = "Local data")
                Spacer(Modifier.height(8.dp))
                Text(
                    text = "Your transactions, imports, pending changes and saved statement files live in this app's private storage, so the whole tracker works without the desktop. The desktop stays the source of truth whenever a sync succeeds.",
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
                Bullet("The full ledger is cached on this phone, so Dashboard, Add and Upload keep working when the desktop is off or unreachable.")
                Bullet("New transactions and statement uploads are saved on the phone first, then sent automatically when the desktop app is reachable.")
                Bullet("The app syncs when you open it, every minute while it stays open, every 15 minutes in the background, and whenever you tap Sync.")
                Bullet("If a sync can't complete, or your session needs renewing, the app keeps your latest synced copy and shows a sign-in prompt instead of hiding your data.")
                Bullet("Your password is sent directly to the desktop app to authenticate and is never stored on this phone. The session token is kept in app-private storage and works with any desktop after its database syncs.")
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

    if (showAddressDialog) {
        AlertDialog(
            onDismissRequest = { showAddressDialog = false },
            title = { Text("Desktop address") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        text = "Use your laptop's Wi-Fi IP and port 8502, or its Tailscale address. Clearing the address keeps your cached data on this phone.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    OutlinedTextField(
                        value = addressInput,
                        onValueChange = {
                            addressInput = it
                            addressError = null
                        },
                        modifier = Modifier.fillMaxWidth(),
                        singleLine = true,
                        label = { Text("Address") },
                        placeholder = { Text("http://192.168.0.8:8502") },
                        isError = addressError != null,
                        supportingText = addressError?.let { message -> { Text(message) } },
                        keyboardOptions = KeyboardOptions(
                            keyboardType = KeyboardType.Uri,
                            imeAction = ImeAction.Done,
                        ),
                        shape = RoundedCornerShape(12.dp),
                    )
                }
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        val trimmed = addressInput.trim()
                        if (trimmed.isNotEmpty() && Validation.normalizeServerUrl(trimmed) == null) {
                            addressError = "Enter a valid address, like http://192.168.0.8:8502"
                        } else {
                            onUpdateServerUrl(trimmed)
                            showAddressDialog = false
                        }
                    },
                ) {
                    Text("Save")
                }
            },
            dismissButton = {
                Row {
                    if (settings.serverUrl.isNotBlank()) {
                        TextButton(
                            onClick = {
                                onUpdateServerUrl("")
                                showAddressDialog = false
                            },
                        ) {
                            Text("Clear address")
                        }
                    }
                    TextButton(onClick = { showAddressDialog = false }) {
                        Text("Cancel")
                    }
                }
            },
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
