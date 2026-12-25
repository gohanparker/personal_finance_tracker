package com.personalfinance.tracker.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color

data class FinanceColors(
    val income: Color,
    val expense: Color,
    val warning: Color,
)

private val DarkFinanceColors = FinanceColors(
    income = Color(0xFF34D399),
    expense = Color(0xFFFB7185),
    warning = Color(0xFFFBBF24),
)

private val LightFinanceColors = FinanceColors(
    income = Color(0xFF047857),
    expense = Color(0xFFE11D48),
    warning = Color(0xFFB45309),
)

val LocalFinanceColors = staticCompositionLocalOf { DarkFinanceColors }

private val DarkColorScheme = darkColorScheme(
    primary = Color(0xFF34D399),
    onPrimary = Color(0xFF03251B),
    primaryContainer = Color(0xFF0C3B2E),
    onPrimaryContainer = Color(0xFFA7F3D0),
    secondary = Color(0xFF7DD3FC),
    onSecondary = Color(0xFF062A3D),
    secondaryContainer = Color(0xFF10344B),
    onSecondaryContainer = Color(0xFFBAE6FD),
    tertiary = Color(0xFFFB7185),
    onTertiary = Color(0xFF3B0714),
    background = Color(0xFF070D18),
    onBackground = Color(0xFFE6EDF7),
    surface = Color(0xFF0E1729),
    onSurface = Color(0xFFE6EDF7),
    surfaceVariant = Color(0xFF16233A),
    onSurfaceVariant = Color(0xFF9FB0C7),
    outline = Color(0xFF33415C),
    outlineVariant = Color(0xFF1F2D45),
    error = Color(0xFFF87171),
    onError = Color(0xFF3B0A0A),
    errorContainer = Color(0xFF4C1D1D),
    onErrorContainer = Color(0xFFFECACA),
    surfaceContainer = Color(0xFF0E1729),
    surfaceContainerHigh = Color(0xFF132037),
    surfaceContainerHighest = Color(0xFF17263F),
    surfaceContainerLow = Color(0xFF0B1322),
)

private val LightColorScheme = lightColorScheme(
    primary = Color(0xFF047857),
    onPrimary = Color.White,
    primaryContainer = Color(0xFFD1FAE5),
    onPrimaryContainer = Color(0xFF064E3B),
    secondary = Color(0xFF0369A1),
    onSecondary = Color.White,
    secondaryContainer = Color(0xFFE0F2FE),
    onSecondaryContainer = Color(0xFF0C4A6E),
    tertiary = Color(0xFFBE123C),
    onTertiary = Color.White,
    background = Color(0xFFF4F7FB),
    onBackground = Color(0xFF0F172A),
    surface = Color(0xFFFFFFFF),
    onSurface = Color(0xFF0F172A),
    surfaceVariant = Color(0xFFE8EEF6),
    onSurfaceVariant = Color(0xFF475569),
    outline = Color(0xFFCBD5E1),
    outlineVariant = Color(0xFFE2E8F0),
    error = Color(0xFFDC2626),
    onError = Color.White,
    errorContainer = Color(0xFFFEE2E2),
    onErrorContainer = Color(0xFF7F1D1D),
    surfaceContainer = Color(0xFFFFFFFF),
    surfaceContainerHigh = Color(0xFFF1F5F9),
    surfaceContainerHighest = Color(0xFFE2E8F0),
    surfaceContainerLow = Color(0xFFF8FAFC),
)

@Composable
fun FinanceTheme(content: @Composable () -> Unit) {
    val dark = isSystemInDarkTheme()
    val colors = if (dark) DarkFinanceColors else LightFinanceColors
    CompositionLocalProvider(LocalFinanceColors provides colors) {
        MaterialTheme(
            colorScheme = if (dark) DarkColorScheme else LightColorScheme,
            content = content,
        )
    }
}
