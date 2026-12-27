package com.personalfinance.tracker

import android.app.Application
import com.personalfinance.tracker.work.SyncScheduler

class FinanceApp : Application() {
    override fun onCreate() {
        super.onCreate()
        // Syncs are foreground/on-demand only now; stop any legacy scheduled work.
        SyncScheduler.cancelLegacySync(this)
    }
}
