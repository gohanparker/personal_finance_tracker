package com.personalfinance.tracker.core

object SessionPolicy {
    /**
     * Keeps the on-device view (Dashboard/Add/Upload/Settings) open whenever this
     * phone has been connected before, even if the session expired or the desktop
     * is unreachable. Onboarding is only for a fresh install or after erasing data.
     */
    fun keepLocalView(
        serverUrl: String,
        hasValidSession: Boolean,
        lastSyncAt: Long,
        hasLocalData: Boolean,
    ): Boolean = serverUrl.isNotBlank() && (hasValidSession || lastSyncAt > 0L || hasLocalData)
}
