package com.personalfinance.tracker.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.AccountBalanceWallet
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.personalfinance.tracker.ui.AuthAction
import com.personalfinance.tracker.ui.Gate
import com.personalfinance.tracker.ui.components.FinanceCard
import com.personalfinance.tracker.ui.components.NoticeBanner
import com.personalfinance.tracker.ui.components.NoticeTone

@Composable
fun OnboardingScreen(
    state: Gate.Onboarding,
    onSubmit: (AuthAction, rawUrl: String, username: String, password: String) -> Unit,
    onFindDesktop: () -> Unit,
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

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background),
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .safeDrawingPadding()
                .imePadding()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 24.dp, vertical = 28.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
        ) {
            Box(
                modifier = Modifier
                    .size(76.dp)
                    .clip(RoundedCornerShape(24.dp))
                    .background(MaterialTheme.colorScheme.primaryContainer),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    imageVector = Icons.Rounded.AccountBalanceWallet,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(40.dp),
                )
            }
            Spacer(Modifier.height(18.dp))
            Text(
                text = "Personal Finance",
                style = MaterialTheme.typography.headlineMedium,
                fontWeight = FontWeight.Bold,
                color = MaterialTheme.colorScheme.onBackground,
                textAlign = TextAlign.Center,
            )
            Spacer(Modifier.height(6.dp))
            Text(
                text = "Your household tracker on this phone, synced with the desktop app on your laptop.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
            )
            Spacer(Modifier.height(24.dp))

            FinanceCard(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(18.dp)) {
                    Text(
                        text = "Connect to your desktop",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                    Spacer(Modifier.height(4.dp))
                    Text(
                        text = "Use the same username and password on every desktop and this phone. If your shared database has no account yet, tap Create account. Passwords for new accounts need at least 12 characters; your password is not stored on this phone.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(Modifier.height(16.dp))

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
                        Spacer(Modifier.height(8.dp))
                    } else if (state.discoveredName != null) {
                        Text(
                            text = "Found ${state.discoveredName} at ${state.prefillUrl}",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.primary,
                        )
                        if (state.desktopAccountConfigured == false) {
                            Spacer(Modifier.height(4.dp))
                            Text(
                                text = "No account exists on this desktop yet — tap Create account to make one.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Spacer(Modifier.height(4.dp))
                    } else if (state.discoveryFailed) {
                        Text(
                            text = "Couldn't find your desktop automatically. Make sure this phone is on the same Wi-Fi, then enter the desktop address below or try Find desktop.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Spacer(Modifier.height(4.dp))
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
                            enabled = !busy,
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
                            enabled = !busy,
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
                        Spacer(Modifier.height(12.dp))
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
                    Spacer(Modifier.height(12.dp))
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

                    if (!state.notice.isNullOrBlank()) {
                        Spacer(Modifier.height(12.dp))
                        NoticeBanner(text = state.notice, tone = NoticeTone.Warning)
                    }
                    if (!state.error.isNullOrBlank()) {
                        Spacer(Modifier.height(12.dp))
                        NoticeBanner(text = state.error, tone = NoticeTone.Error)
                    }

                    Spacer(Modifier.height(18.dp))
                    Button(
                        onClick = { submit(AuthAction.LOGIN) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(52.dp),
                        enabled = !busy && !state.discovering,
                        shape = RoundedCornerShape(14.dp),
                    ) {
                        if (state.busyAction == AuthAction.LOGIN) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(18.dp),
                                strokeWidth = 2.dp,
                                color = MaterialTheme.colorScheme.onPrimary,
                            )
                            Spacer(Modifier.size(10.dp))
                            Text("Signing in…")
                        } else {
                            Text("Log in")
                        }
                    }
                    Spacer(Modifier.height(10.dp))
                    OutlinedButton(
                        onClick = { submit(AuthAction.REGISTER) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(52.dp),
                        enabled = !busy && !state.discovering,
                        shape = RoundedCornerShape(14.dp),
                    ) {
                        if (state.busyAction == AuthAction.REGISTER) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(18.dp),
                                strokeWidth = 2.dp,
                                color = MaterialTheme.colorScheme.primary,
                            )
                            Spacer(Modifier.size(10.dp))
                            Text("Creating account…")
                        } else {
                            Text("Create account")
                        }
                    }
                }
            }

            Spacer(Modifier.height(20.dp))
            Text(
                text = "Start the desktop tracker first (startup\\start-local.bat). On the same Wi-Fi this app finds it automatically; for Tailscale or other networks enter the desktop address (http://<laptop-ip>:8502).",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
            )
        }
    }
}
