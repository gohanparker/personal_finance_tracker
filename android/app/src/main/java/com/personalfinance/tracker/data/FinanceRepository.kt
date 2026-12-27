package com.personalfinance.tracker.data

import androidx.room.withTransaction
import com.personalfinance.tracker.core.ImportRecord
import com.personalfinance.tracker.core.Snapshot
import com.personalfinance.tracker.core.Transaction
import com.personalfinance.tracker.data.db.AppDatabase
import com.personalfinance.tracker.data.db.ImportEntity
import com.personalfinance.tracker.data.db.MetaEntity
import com.personalfinance.tracker.data.db.PendingState
import com.personalfinance.tracker.data.db.PendingTransactionEntity
import com.personalfinance.tracker.data.db.PendingUploadEntity
import com.personalfinance.tracker.data.db.TransactionEntity
import com.personalfinance.tracker.data.db.toModel
import com.personalfinance.tracker.data.network.SnapshotParser
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.map

data class SnapshotMeta(
    val accounts: List<String> = emptyList(),
    val currencies: List<String> = emptyList(),
)

class FinanceRepository(private val db: AppDatabase) {
    private val dao = db.financeDao()

    fun observeTransactions(): Flow<List<Transaction>> =
        dao.observeTransactions().map { items -> items.map { it.toModel() } }

    fun observePendingTransactions(): Flow<List<PendingTransactionEntity>> =
        dao.observePendingTransactions()

    fun observePendingUploads(): Flow<List<PendingUploadEntity>> =
        dao.observePendingUploads()

    fun observeImports(): Flow<List<ImportRecord>> =
        dao.observeImports().map { items -> items.map { it.toModel() } }

    fun observeMeta(): Flow<SnapshotMeta> =
        dao.observeMeta().map { entries ->
            val byKey = entries.associate { it.key to it.value }
            SnapshotMeta(
                accounts = SnapshotParser.decodeStringList(byKey[META_ACCOUNTS]),
                currencies = SnapshotParser.decodeStringList(byKey[META_CURRENCIES]),
            )
        }

    suspend fun hasLocalData(): Boolean = dao.localRowCount() > 0

    suspend fun addPendingTransaction(item: PendingTransactionEntity) {
        dao.upsertPendingTransaction(item)
    }

    suspend fun addPendingUpload(item: PendingUploadEntity) {
        dao.upsertPendingUpload(item)
    }

    suspend fun pendingTransactionsToPush(): List<PendingTransactionEntity> =
        dao.pendingTransactionsToPush()

    suspend fun pendingUploadsToPush(): List<PendingUploadEntity> =
        dao.pendingUploadsToPush()

    suspend fun markTransactionSent(id: String) {
        dao.updatePendingTransactionState(id, PendingState.SENT, null)
    }

    suspend fun markTransactionFailed(id: String, message: String) {
        dao.updatePendingTransactionState(id, PendingState.FAILED, message.take(500))
    }

    suspend fun markUploadFailed(id: String, message: String) {
        dao.updatePendingUploadState(id, PendingState.FAILED, message.take(500))
    }

    suspend fun deletePendingTransaction(id: String) {
        dao.deletePendingTransaction(id)
    }

    suspend fun deletePendingUpload(id: String) {
        dao.deletePendingUpload(id)
    }

    suspend fun applySnapshot(snapshot: Snapshot) {
        val snapshotIds = snapshot.transactions.mapTo(HashSet()) { it.transactionId }
        db.withTransaction {
            dao.clearTransactions()
            if (snapshot.transactions.isNotEmpty()) {
                dao.insertTransactions(snapshot.transactions.map { it.toEntity() })
            }
            dao.clearImports()
            if (snapshot.imports.isNotEmpty()) {
                dao.insertImports(snapshot.imports.map { it.toEntity() })
            }
            dao.upsertMeta(
                listOf(
                    MetaEntity(META_ACCOUNTS, SnapshotParser.encodeStringList(snapshot.accounts)),
                    MetaEntity(META_CURRENCIES, SnapshotParser.encodeStringList(snapshot.currencies)),
                ),
            )
            for (item in dao.pendingTransactions()) {
                if (snapshotIds.contains(item.transactionId)) {
                    dao.deletePendingTransaction(item.transactionId)
                }
            }
        }
    }

    suspend fun clearAll() {
        db.withTransaction {
            dao.clearTransactions()
            dao.clearImports()
            dao.clearPendingTransactions()
            dao.clearPendingUploads()
            dao.clearMeta()
        }
    }

    private fun Transaction.toEntity(): TransactionEntity = TransactionEntity(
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

    private fun ImportRecord.toEntity(): ImportEntity = ImportEntity(
        fileName = fileName,
        status = status,
        transactionCount = transactionCount,
        errorMessage = errorMessage,
        syncedAt = syncedAt,
    )

    companion object {
        const val META_ACCOUNTS = "accounts"
        const val META_CURRENCIES = "currencies"
    }
}
