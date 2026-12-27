package com.personalfinance.tracker.core

object SessionPolicy {
    /**
     * Keeps the on-device view (Dashboard/Add/Upload/Settings) open whenever this
     * phone has a valid session or has been connected before, even if the session
     * expired, the desktop is unreachable, or the desktop address was cleared.
     * Onboarding is only for a fresh install or after erasing data.
     */
    fun keepLocalView(
        hasValidSession: Boolean,
        lastSyncAt: Long,
        hasLocalData: Boolean,
    ): Boolean = hasValidSession || lastSyncAt > 0L || hasLocalData
}
