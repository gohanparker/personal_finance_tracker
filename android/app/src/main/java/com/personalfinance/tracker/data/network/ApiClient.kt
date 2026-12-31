package com.personalfinance.tracker.data.network

import com.personalfinance.tracker.core.Snapshot
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.util.concurrent.TimeUnit

class ApiException(
    val statusCode: Int,
    val code: String,
    message: String,
) : Exception(message)

class ApiClient(private val client: OkHttpClient = defaultClient()) {
    private val jsonMediaType = "application/json; charset=utf-8".toMediaType()

    fun login(baseUrl: String, username: String, password: String): LoginResult =
        authenticate("/api/login", baseUrl, username, password)

    fun register(baseUrl: String, username: String, password: String): LoginResult =
        authenticate("/api/register", baseUrl, username, password)

    private fun authenticate(path: String, baseUrl: String, username: String, password: String): LoginResult {
        val body = JSONObject()
            .put("username", username)
            .put("password", password)
            .toString()
            .toRequestBody(jsonMediaType)
        val request = Request.Builder()
            .url(endpoint(baseUrl, path))
            .post(body)
            .build()
        val payload = execute(request)
        return try {
            SnapshotParser.parseLogin(payload.toString())
        } catch (exc: Exception) {
            throw ApiException(502, "invalid_response", "Unexpected response from the desktop app.")
        }
    }

    fun logout(baseUrl: String, token: String) {
        val request = authorized(baseUrl, token)
            .url(endpoint(baseUrl, "/api/logout"))
            .post("{}".toRequestBody(jsonMediaType))
            .build()
        execute(request)
    }

    fun sync(baseUrl: String, token: String): Snapshot {
        val request = authorized(baseUrl, token)
            .url(endpoint(baseUrl, "/api/sync"))
            .get()
            .build()
        val payload = execute(request).toString()
        return try {
            SnapshotParser.parseSnapshot(payload)
        } catch (exc: Exception) {
            throw ApiException(502, "invalid_response", "The desktop app sent an unexpected sync response.")
        }
    }

    fun postTransaction(baseUrl: String, token: String, payload: JSONObject) {
        val body = payload.toString().toRequestBody(jsonMediaType)
        val request = authorized(baseUrl, token)
            .url(endpoint(baseUrl, "/api/transactions"))
            .post(body)
            .build()
        execute(request)
    }

    fun uploadStatement(
        baseUrl: String,
        token: String,
        accountId: String,
        fileName: String,
        file: File,
    ) {
        val mime = if (fileName.lowercase().endsWith(".pdf")) "application/pdf" else "text/csv"
        val multipart = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart("account", accountId)
            .addFormDataPart("file", fileName, file.asRequestBody(mime.toMediaType()))
            .build()
        val request = authorized(baseUrl, token)
            .url(endpoint(baseUrl, "/api/upload"))
            .post(multipart)
            .build()
        execute(request)
    }

    private fun endpoint(baseUrl: String, path: String): String = baseUrl.trimEnd('/') + path

    private fun authorized(baseUrl: String, token: String): Request.Builder =
        Request.Builder()
            .header("Authorization", "Bearer $token")
            .header("Accept", "application/json")

    private fun execute(request: Request): JSONObject {
        val response = try {
            client.newCall(request).execute()
        } catch (exc: IOException) {
            throw ApiException(
                0,
                "network",
                "Can't reach the desktop app. Check the laptop is on and connected, then try again.",
            )
        } catch (exc: IllegalArgumentException) {
            throw ApiException(0, "invalid_url", "That server address doesn't look right.")
        }
        response.use { res ->
            val text = try {
                res.body?.string().orEmpty()
            } catch (exc: IOException) {
                throw ApiException(0, "network", "The connection to the desktop app was interrupted.")
            }
            if (!res.isSuccessful) {
                throw errorFromResponse(res.code, text)
            }
            if (text.isBlank()) return JSONObject()
            return try {
                JSONObject(text)
            } catch (exc: Exception) {
                throw ApiException(res.code, "invalid_response", "Unexpected response from the desktop app.")
            }
        }
    }

    private fun errorFromResponse(status: Int, body: String): ApiException {
        var code = "http_error"
        var message = when (status) {
            401 -> "Your session has expired. Sign in with your username and password to reconnect."
            429 -> "Too many incorrect attempts. Wait a few minutes and try again."
            else -> "The desktop app returned an error ($status)."
        }
        try {
            val json = JSONObject(body)
            if (!json.isNull("error")) {
                code = json.optString("error", code).ifBlank { code }
            }
            if (!json.isNull("message")) {
                message = json.optString("message", message).ifBlank { message }
            }
        } catch (exc: Exception) {
            // Keep the generic message when the error body is not JSON.
        }
        return ApiException(status, code, message)
    }

    companion object {
        fun defaultClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(8, TimeUnit.SECONDS)
            .readTimeout(45, TimeUnit.SECONDS)
            .writeTimeout(120, TimeUnit.SECONDS)
            .callTimeout(180, TimeUnit.SECONDS)
            .retryOnConnectionFailure(true)
            .build()
    }
}
