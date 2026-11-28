package com.remoteplus.remote

import android.os.SystemClock
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/**
 * Probes http://<host>:<port>/api/info to verify reachability, measure RTT latency,
 * and enrich device metadata (OS, session type, hostname, and virtual mic readiness).
 */
class HostProbe {

    sealed class Result {
        data class Success(val device: RemoteDevice) : Result()
        data class Failure(val reason: String) : Result()
    }

    private val client = OkHttpClient.Builder()
        .connectTimeout(1800, TimeUnit.MILLISECONDS)
        .readTimeout(1800, TimeUnit.MILLISECONDS)
        .callTimeout(2500, TimeUnit.MILLISECONDS)
        .build()

    private val executor: ExecutorService = Executors.newFixedThreadPool(4)

    fun probe(
        host: String,
        port: Int = RemoteDevice.DEFAULT_PORT,
        discoverySource: String = "Manual",
        isSaved: Boolean = false,
        onResult: (Result) -> Unit
    ) {
        val cleanHost = host.trim()
        if (cleanHost.isEmpty()) {
            onResult(Result.Failure("Host IP cannot be empty"))
            return
        }

        executor.execute {
            val startMs = SystemClock.elapsedRealtime()
            val url = "http://$cleanHost:$port/api/info"
            val request = Request.Builder()
                .url(url)
                .header("Accept", "application/json")
                .build()

            try {
                client.newCall(request).execute().use { response ->
                    val latency = (SystemClock.elapsedRealtime() - startMs).coerceAtLeast(1L)
                    if (!response.isSuccessful) {
                        onResult(Result.Failure("Host responded with HTTP ${response.code}"))
                        return@use
                    }
                    val body = response.body?.string().orEmpty()
                    val json = JSONObject(body)
                    val device = RemoteDevice(
                        id = json.optString("id", "$cleanHost:$port").ifBlank { "$cleanHost:$port" },
                        name = json.optString("name", cleanHost).ifBlank { cleanHost },
                        host = cleanHost,
                        port = json.optInt("port", port),
                        os = json.optString("os", "Desktop"),
                        sessionType = json.optString("session_type", ""),
                        micReady = json.optBoolean("mic_ready", false),
                        micDevice = json.optString("mic_device", ""),
                        isOnline = true,
                        isSaved = isSaved,
                        latencyMs = latency,
                        discoverySource = discoverySource,
                        lastSeenMs = System.currentTimeMillis()
                    )
                    onResult(Result.Success(device))
                }
            } catch (e: Exception) {
                val msg = e.message?.take(120) ?: "Unreachable"
                onResult(Result.Failure("Cannot reach $cleanHost:$port ($msg)"))
            }
        }
    }

    fun shutdown() {
        executor.shutdownNow()
    }
}
