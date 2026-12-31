package com.personalfinance.tracker.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Lock
import androidx.compose.material.icons.rounded.Person
import androidx.compose.material.icons.rounded.Router
import androidx.compose.material.icons.rounded.Search
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.personalfinance.tracker.ui.AuthAction
import com.personalfinance.tracker.ui.SignInOverlayState
import com.personalfinance.tracker.ui.components.NoticeBanner
import com.personalfinance.tracker.ui.components.NoticeTone

@Composable
fun SignInDialog(
    state: SignInOverlayState,
    onSubmit: (AuthAction, rawUrl: String, username: String, password: String) -> Unit,
    onFindDesktop: () -> Unit,
    onDismiss: () -> Unit,
) {
    var username by rememberSaveable { mutableStateOf(state.prefillUsername) }
    var password by rememberSaveable { mutableStateOf("") }
    var url by rememberSaveable { mutableStateOf(state.prefillUrl) }
    var urlTouched by rememberSaveable { mutableStateOf(false) }
    var showAddress by rememberSaveable { mutableStateOf(state.manualAddressRequired) }

    LaunchedEffect(state.prefillUsername) {
        if (username.isBlank() && state.prefillUsername.isNotBlank()) username = state.prefillUsername
    }
    LaunchedEffect(state.prefillUrl) {
        if (!urlTouched && state.prefillUrl.isNotBlank()) url = state.prefillUrl
    }
    LaunchedEffect(state.manualAddressRequired) {
        if (state.manualAddressRequired) showAddress = true
    }

    val busy = state.busyAction != null

    fun submit(action: AuthAction) {
        if (!busy) onSubmit(action, url, username, password)
    }

    Dialog(
        onDismissRequest = { if (!busy) onDismiss() },
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Surface(
            modifier = Modifier
                .padding(horizontal = 20.dp)
                .widthIn(max = 480.dp)
                .fillMaxWidth()
                .imePadding(),
            shape = RoundedCornerShape(20.dp),
            color = MaterialTheme.colorScheme.surface,
            tonalElevation = 3.dp,
        ) {
            Column(
                modifier = Modifier
                    .verticalScroll(rememberScrollState())
                    .padding(20.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(
                    text = "Sign in to sync",
                    style = MaterialTheme.typography.titleLarge,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurface,
                )
                Text(
                    text = "Your latest synced data stays on this phone. Enter your username and password to resume syncing with any available desktop; the password is not stored on this phone.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )

                if (state.discovering) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp,
                        )
                        Spacer(Modifier.width(8.dp))
                        Text(
                            text = "Looking for your desktop on this Wi-Fi…",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                } else if (state.discoveredName != null) {
                    Text(
                        text = "Found ${state.discoveredName} at ${state.prefillUrl}",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.primary,
                    )
                    if (state.desktopAccountConfigured == false) {
                        Text(
                            text = "No account exists on this desktop yet — tap Create account to make one.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                } else if (state.discoveryFailed) {
                    Text(
                        text = "Couldn't find your desktop automatically. Make sure this phone is on the same Wi-Fi, then enter the desktop address or try Find desktop.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    TextButton(
                        onClick = onFindDesktop,
                        enabled = !busy && !state.discovering,
                    ) {
                        Icon(
                            imageVector = Icons.Rounded.Search,
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                        )
                        Spacer(Modifier.width(4.dp))
                        Text("Find desktop")
                    }
                    TextButton(
                        onClick = { showAddress = !showAddress },
                        enabled = !busy && !state.discovering,
                    ) {
                        Text(if (showAddress) "Hide address" else "Enter address")
                    }
                }

                if (showAddress || state.manualAddressRequired) {
                    OutlinedTextField(
                        value = url,
                        onValueChange = {
                            url = it
                            urlTouched = true
                        },
                        modifier = Modifier.fillMaxWidth(),
                        enabled = !busy && !state.discovering,
                        singleLine = true,
                        label = { Text("Desktop address") },
                        placeholder = { Text("http://192.168.0.8:8502") },
                        leadingIcon = {
                            Icon(imageVector = Icons.Rounded.Router, contentDescription = null)
                        },
                        keyboardOptions = KeyboardOptions(
                            keyboardType = KeyboardType.Uri,
                            imeAction = ImeAction.Next,
                        ),
                        shape = RoundedCornerShape(14.dp),
                    )
                }
                OutlinedTextField(
                    value = username,
                    onValueChange = { username = it.take(32) },
                    modifier = Modifier.fillMaxWidth(),
                    enabled = !busy,
                    singleLine = true,
                    label = { Text("Username") },
                    placeholder = { Text("e.g. alex") },
                    leadingIcon = {
                        Icon(imageVector = Icons.Rounded.Person, contentDescription = null)
                    },
                    keyboardOptions = KeyboardOptions(
                        keyboardType = KeyboardType.Ascii,
                        imeAction = ImeAction.Next,
                    ),
                    shape = RoundedCornerShape(14.dp),
                )
                OutlinedTextField(
                    value = password,
                    onValueChange = { password = it.take(128) },
                    modifier = Modifier.fillMaxWidth(),
                    enabled = !busy,
                    singleLine = true,
                    label = { Text("Password") },
                    placeholder = { Text("12+ characters for new accounts") },
                    leadingIcon = {
                        Icon(imageVector = Icons.Rounded.Lock, contentDescription = null)
                    },
                    visualTransformation = PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(
                        keyboardType = KeyboardType.Password,
                        imeAction = ImeAction.Done,
                    ),
                    keyboardActions = KeyboardActions(onDone = { submit(AuthAction.LOGIN) }),
                    shape = RoundedCornerShape(14.dp),
                )
                if (!state.error.isNullOrBlank()) {
                    NoticeBanner(text = state.error, tone = NoticeTone.Error)
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    OutlinedButton(
                        onClick = { submit(AuthAction.REGISTER) },
                        modifier = Modifier.weight(1f),
                        enabled = !busy && !state.discovering,
                        shape = RoundedCornerShape(12.dp),
                    ) {
                        if (state.busyAction == AuthAction.REGISTER) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(16.dp),
                                strokeWidth = 2.dp,
                            )
                            Spacer(Modifier.size(6.dp))
                            Text("Creating…")
                        } else {
                            Text("Create account")
                        }
                    }
                    Button(
                        onClick = { submit(AuthAction.LOGIN) },
                        modifier = Modifier.weight(1f),
                        enabled = !busy && !state.discovering,
                        shape = RoundedCornerShape(12.dp),
                    ) {
                        if (state.busyAction == AuthAction.LOGIN) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(16.dp),
                                strokeWidth = 2.dp,
                                color = MaterialTheme.colorScheme.onPrimary,
                            )
                            Spacer(Modifier.size(6.dp))
                            Text("Signing in…")
                        } else {
                            Text("Log in")
                        }
                    }
                }
                TextButton(
                    onClick = onDismiss,
                    enabled = !busy,
                    modifier = Modifier.align(Alignment.End),
                ) {
                    Text("Cancel")
                }
            }
        }
    }
}
