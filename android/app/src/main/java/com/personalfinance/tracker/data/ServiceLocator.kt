package com.personalfinance.tracker.data

import android.content.Context
import com.personalfinance.tracker.data.db.AppDatabase
import com.personalfinance.tracker.data.network.ApiClient

object ServiceLocator {
    @Volatile private var database: AppDatabase? = null
    @Volatile private var settingsRepository: SettingsRepository? = null
    @Volatile private var apiClient: ApiClient? = null
    @Volatile private var financeRepository: FinanceRepository? = null
    @Volatile private var uploadStore: PendingUploadStore? = null
    @Volatile private var syncManager: SyncManager? = null

    fun database(context: Context): AppDatabase =
        database ?: synchronized(this) {
            database ?: AppDatabase.build(context.applicationContext).also { database = it }
        }

    fun settings(context: Context): SettingsRepository =
        settingsRepository ?: synchronized(this) {
            settingsRepository ?: SettingsRepository(context.applicationContext).also {
                settingsRepository = it
            }
        }

    fun api(): ApiClient =
        apiClient ?: synchronized(this) {
            apiClient ?: ApiClient().also { apiClient = it }
        }

    fun repository(context: Context): FinanceRepository =
        financeRepository ?: synchronized(this) {
            financeRepository ?: FinanceRepository(database(context)).also { financeRepository = it }
        }

    fun uploadStore(context: Context): PendingUploadStore =
        uploadStore ?: synchronized(this) {
            uploadStore ?: PendingUploadStore(context.applicationContext).also { uploadStore = it }
        }

    fun syncManager(context: Context): SyncManager =
        syncManager ?: synchronized(this) {
            syncManager ?: SyncManager(
                settingsRepo = settings(context),
                repository = repository(context),
                uploadStore = uploadStore(context),
                api = api(),
            ).also { syncManager = it }
        }
}
