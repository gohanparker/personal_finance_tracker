package com.personalfinance.tracker

import android.app.Application
import com.personalfinance.tracker.work.SyncScheduler

class FinanceApp : Application() {
    override fun onCreate() {
        super.onCreate()
        SyncScheduler.schedulePeriodic(this)
    }
}
