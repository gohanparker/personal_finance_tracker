package com.personalfinance.tracker.data.db

import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import android.content.Context
import com.personalfinance.tracker.core.ImportRecord
import com.personalfinance.tracker.core.Transaction
import kotlinx.coroutines.flow.Flow
import java.time.Instant

object PendingState {
    const val QUEUED = "pending"
    const val SENT = "sent"
    const val FAILED = "failed"
}

@Entity(tableName = "transactions")
data class TransactionEntity(
    @PrimaryKey val transactionId: String,
    val accountId: String,
    val date: String,
    val description: String,
    val counterparty: String?,
    val categoryId: String,
    val transactionType: String,
    val amount: Double,
    val currency: String,
    val sourceSystem: String,
    val loadedAt: String?,
)

@Entity(tableName = "pending_transactions")
data class PendingTransactionEntity(
    @PrimaryKey val transactionId: String,
    val date: String,
    val description: String,
    val counterparty: String?,
    val categoryInput: String?,
    val transactionType: String,
    val amount: Double,
    val currency: String,
    val accountId: String,
    val createdAt: Long,
    val state: String,
    val error: String?,
)

@Entity(tableName = "pending_uploads")
data class PendingUploadEntity(
    @PrimaryKey val id: String,
    val accountId: String,
    val fileName: String,
    val sizeBytes: Long,
    val localPath: String,
    val createdAt: Long,
    val state: String,
    val error: String?,
)

@Entity(tableName = "imports")
data class ImportEntity(
    @PrimaryKey val fileName: String,
    val status: String,
    val transactionCount: Int,
    val errorMessage: String?,
    val syncedAt: String?,
)

@Entity(tableName = "meta")
data class MetaEntity(
    @PrimaryKey val key: String,
    val value: String,
)

fun TransactionEntity.toModel(): Transaction = Transaction(
    transactionId = transactionId,
    accountId = accountId,
    date = date,
    description = description,
    counterparty = counterparty,
    categoryId = categoryId,
    transactionType = transactionType,
    amount = amount,
    currency = currency,
    sourceSystem = sourceSystem,
    loadedAt = loadedAt,
)

fun PendingTransactionEntity.toModel(): Transaction = Transaction(
    transactionId = transactionId,
    accountId = accountId,
    date = date,
    description = description,
    counterparty = counterparty,
    categoryId = categoryInput ?: "uncategorized",
    transactionType = transactionType,
    amount = amount,
    currency = currency,
    sourceSystem = "mobile_manual",
    loadedAt = null,
    pending = true,
    pendingState = state,
    pendingError = error,
    sortTimestamp = Instant.ofEpochMilli(createdAt).toString(),
)

fun ImportEntity.toModel(): ImportRecord = ImportRecord(
    fileName = fileName,
    status = status,
    transactionCount = transactionCount,
    errorMessage = errorMessage,
    syncedAt = syncedAt,
)

@Dao
interface FinanceDao {
    @Query("SELECT * FROM transactions")
    fun observeTransactions(): Flow<List<TransactionEntity>>

    @Query("SELECT * FROM pending_transactions ORDER BY createdAt DESC")
    fun observePendingTransactions(): Flow<List<PendingTransactionEntity>>

    @Query("SELECT * FROM pending_uploads ORDER BY createdAt DESC")
    fun observePendingUploads(): Flow<List<PendingUploadEntity>>

    @Query("SELECT * FROM imports ORDER BY syncedAt DESC LIMIT 15")
    fun observeImports(): Flow<List<ImportEntity>>

    @Query("SELECT * FROM meta")
    fun observeMeta(): Flow<List<MetaEntity>>

    @Query("SELECT (SELECT COUNT(*) FROM transactions) + (SELECT COUNT(*) FROM imports) + (SELECT COUNT(*) FROM pending_transactions) + (SELECT COUNT(*) FROM pending_uploads) + (SELECT COUNT(*) FROM meta)")
    suspend fun localRowCount(): Int

    @Query("SELECT * FROM pending_transactions ORDER BY createdAt ASC")
    suspend fun pendingTransactions(): List<PendingTransactionEntity>

    @Query("SELECT * FROM pending_transactions WHERE state = 'pending' ORDER BY createdAt ASC")
    suspend fun pendingTransactionsToPush(): List<PendingTransactionEntity>

    @Query("SELECT * FROM pending_uploads WHERE state = 'pending' ORDER BY createdAt ASC")
    suspend fun pendingUploadsToPush(): List<PendingUploadEntity>

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertPendingTransaction(item: PendingTransactionEntity)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertPendingUpload(item: PendingUploadEntity)

    @Query("UPDATE pending_transactions SET state = :state, error = :error WHERE transactionId = :id")
    suspend fun updatePendingTransactionState(id: String, state: String, error: String?)

    @Query("UPDATE pending_uploads SET state = :state, error = :error WHERE id = :id")
    suspend fun updatePendingUploadState(id: String, state: String, error: String?)

    @Query("DELETE FROM pending_transactions WHERE transactionId = :id")
    suspend fun deletePendingTransaction(id: String)

    @Query("DELETE FROM pending_uploads WHERE id = :id")
    suspend fun deletePendingUpload(id: String)

    @Query("DELETE FROM transactions")
    suspend fun clearTransactions()

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun insertTransactions(items: List<TransactionEntity>)

    @Query("DELETE FROM imports")
    suspend fun clearImports()

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun insertImports(items: List<ImportEntity>)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertMeta(items: List<MetaEntity>)

    @Query("DELETE FROM pending_transactions")
    suspend fun clearPendingTransactions()

    @Query("DELETE FROM pending_uploads")
    suspend fun clearPendingUploads()

    @Query("DELETE FROM meta")
    suspend fun clearMeta()
}

@Database(
    entities = [
        TransactionEntity::class,
        PendingTransactionEntity::class,
        PendingUploadEntity::class,
        ImportEntity::class,
        MetaEntity::class,
    ],
    version = 1,
    exportSchema = false,
)
abstract class AppDatabase : RoomDatabase() {
    abstract fun financeDao(): FinanceDao

    companion object {
        fun build(context: Context): AppDatabase =
            Room.databaseBuilder(context.applicationContext, AppDatabase::class.java, "finance.db")
                .build()
    }
}
