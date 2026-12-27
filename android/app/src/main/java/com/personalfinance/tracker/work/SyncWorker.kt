package com.personalfinance.tracker.work

import android.content.Context
import androidx.work.CoroutineWorker
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.personalfinance.tracker.data.ServiceLocator

class SyncWorker(appContext: Context, params: WorkerParameters) : CoroutineWorker(appContext, params) {
    override suspend fun doWork(): Result {
        return try {
            ServiceLocator.syncManager(applicationContext).sync()
            Result.success()
        } catch (exc: Exception) {
            Result.success()
        }
    }
}

object SyncScheduler {
    private const val LEGACY_PERIODIC_WORK = "finance-periodic-sync"
    private const val LEGACY_IMMEDIATE_WORK = "finance-sync-now"

    /**
     * Syncs now run only when the app is opened or brought back to the foreground,
     * right after queuing changes, and on demand. Cancel any periodic or one-off
     * background sync work left over from older builds of the app.
     */
    fun cancelLegacySync(context: Context) {
        val manager = WorkManager.getInstance(context.applicationContext)
        manager.cancelUniqueWork(LEGACY_IMMEDIATE_WORK)
        manager.cancelUniqueWork(LEGACY_PERIODIC_WORK)
    }
}
