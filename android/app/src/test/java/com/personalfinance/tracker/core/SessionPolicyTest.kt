package com.personalfinance.tracker.core

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SessionPolicyTest {
    @Test
    fun keepsMainViewOpenWithValidSession() {
        assertTrue(SessionPolicy.keepLocalView(true, 0L, false))
        assertTrue(SessionPolicy.keepLocalView(true, 1_700_000_000_000L, true))
    }

    @Test
    fun keepsCachedDataWhenSessionExpiredRevokedOrAddressCleared() {
        assertTrue(SessionPolicy.keepLocalView(false, 1_700_000_000_000L, false))
        assertTrue(SessionPolicy.keepLocalView(false, 0L, true))
        assertTrue(SessionPolicy.keepLocalView(false, 1_700_000_000_000L, true))
    }

    @Test
    fun requiresOnboardingWhenNeverConnectedOrErased() {
        assertFalse(SessionPolicy.keepLocalView(false, 0L, false))
    }
}
