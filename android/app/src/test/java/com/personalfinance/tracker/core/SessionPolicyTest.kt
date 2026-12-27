package com.personalfinance.tracker.core

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SessionPolicyTest {
    @Test
    fun keepsMainViewOpenWithValidSession() {
        assertTrue(SessionPolicy.keepLocalView("http://192.168.0.8:8502", true, 0L, false))
    }

    @Test
    fun keepsCachedDataWhenSessionExpiredOrRevoked() {
        assertTrue(SessionPolicy.keepLocalView("http://192.168.0.8:8502", false, 1_700_000_000_000L, false))
        assertTrue(SessionPolicy.keepLocalView("http://192.168.0.8:8502", false, 0L, true))
    }

    @Test
    fun requiresOnboardingWhenNeverConnectedOrErased() {
        assertFalse(SessionPolicy.keepLocalView("", false, 0L, false))
        assertFalse(SessionPolicy.keepLocalView("", false, 1_700_000_000_000L, true))
        assertFalse(SessionPolicy.keepLocalView("http://192.168.0.8:8502", false, 0L, false))
    }
}
