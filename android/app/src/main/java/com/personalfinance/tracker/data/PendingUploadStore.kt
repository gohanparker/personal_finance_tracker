package com.personalfinance.tracker.data

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import com.personalfinance.tracker.core.Validation
import java.io.File
import java.io.FileOutputStream
import java.io.IOException

class UploadException(message: String) : Exception(message)

data class StoredUpload(
    val fileName: String,
    val sizeBytes: Long,
    val file: File,
)

class PendingUploadStore(private val context: Context) {
    private val directory: File
        get() = File(context.filesDir, "pending_uploads").apply { mkdirs() }

    fun copyFromUri(uri: Uri): StoredUpload {
        val resolver = context.contentResolver
        var displayName = "statement"
        var sizeHint = -1L
        try {
            resolver.query(
                uri,
                arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE),
                null,
                null,
                null,
            )?.use { cursor ->
                if (cursor.moveToFirst()) {
                    val nameIndex = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (nameIndex >= 0 && !cursor.isNull(nameIndex)) {
                        cursor.getString(nameIndex)?.let { displayName = it }
                    }
                    val sizeIndex = cursor.getColumnIndex(OpenableColumns.SIZE)
                    if (sizeIndex >= 0 && !cursor.isNull(sizeIndex)) {
                        sizeHint = cursor.getLong(sizeIndex)
                    }
                }
            }
        } catch (exc: Exception) {
            // Fall back to defaults when the provider cannot supply metadata.
        }

        val safeName = Validation.sanitizeUploadName(displayName)
        if (!Validation.isSupportedStatementName(safeName)) {
            throw UploadException("Only CSV and PDF statements are supported.")
        }
        if (sizeHint > Validation.MAX_UPLOAD_BYTES) {
            throw UploadException("That file is larger than 25 MB.")
        }

        val target = File(directory, "${System.currentTimeMillis()}_$safeName")
        var total = 0L
        try {
            val input = resolver.openInputStream(uri)
                ?: throw UploadException("Could not open that file.")
            input.use { source ->
                FileOutputStream(target).use { output ->
                    val buffer = ByteArray(64 * 1024)
                    while (true) {
                        val read = source.read(buffer)
                        if (read < 0) break
                        total += read
                        if (total > Validation.MAX_UPLOAD_BYTES) {
                            throw UploadException("That file is larger than 25 MB.")
                        }
                        output.write(buffer, 0, read)
                    }
                }
            }
        } catch (exc: UploadException) {
            target.delete()
            throw exc
        } catch (exc: IOException) {
            target.delete()
            throw UploadException("Could not read that file from the phone.")
        } catch (exc: SecurityException) {
            target.delete()
            throw UploadException("The phone didn't allow access to that file.")
        }

        if (total <= 0L) {
            target.delete()
            throw UploadException("That file is empty.")
        }
        return StoredUpload(fileName = safeName, sizeBytes = total, file = target)
    }

    fun delete(path: String) {
        try {
            File(path).delete()
        } catch (exc: Exception) {
            // Best-effort cleanup.
        }
    }

    fun clear() {
        try {
            directory.listFiles()?.forEach { it.delete() }
        } catch (exc: Exception) {
            // Best-effort cleanup.
        }
    }
}
