package com.remoteplus.remote

import org.json.JSONObject

/**
 * Represents a discoverable or previously saved RemotePlus desktop host on local Wi-Fi.
 */
data class RemoteDevice(
    val id: String,
    val name: String,
    val host: String,
    val port: Int = DEFAULT_PORT,
    val os: String = "Desktop",
    val sessionType: String = "",
    val micReady: Boolean = false,
    val micDevice: String = "",
    val isOnline: Boolean = false,
    val isSaved: Boolean = false,
    val latencyMs: Long? = null,
    val discoverySource: String = "mDNS",
    val lastSeenMs: Long = System.currentTimeMillis()
) {
    val baseUrl: String
        get() = "http://$host:$port"

    val audioWsUrl: String
        get() = "ws://$host:$port/ws/audio"

    fun displayOs(): String {
        return when {
            os.equals("Windows", ignoreCase = true) -> "Windows"
            os.equals("Linux", ignoreCase = true) && sessionType.isNotBlank() ->
                "Linux · ${sessionType.replaceFirstChar { it.uppercase() }}"
            os.isNotBlank() -> os
            else -> "Desktop"
        }
    }

    fun toJson(): JSONObject = JSONObject().apply {
        put("id", id)
        put("name", name)
        put("host", host)
        put("port", port)
        put("os", os)
        put("sessionType", sessionType)
        put("micReady", micReady)
        put("micDevice", micDevice)
        put("lastSeenMs", lastSeenMs)
    }

    companion object {
        const val DEFAULT_PORT = 8765
        const val UDP_DISCOVERY_PORT = 8766

        fun fromJson(obj: JSONObject, isSaved: Boolean = true): RemoteDevice? {
            val host = obj.optString("host", "").trim()
            if (host.isEmpty()) return null
            val port = obj.optInt("port", DEFAULT_PORT)
            val id = obj.optString("id", "$host:$port").ifBlank { "$host:$port" }
            val name = obj.optString("name", host).ifBlank { host }
            return RemoteDevice(
                id = id,
                name = name,
                host = host,
                port = port,
                os = obj.optString("os", "Desktop"),
                sessionType = obj.optString("sessionType", ""),
                micReady = obj.optBoolean("micReady", false),
                micDevice = obj.optString("micDevice", ""),
                isOnline = false,
                isSaved = isSaved,
                latencyMs = null,
                discoverySource = "Saved",
                lastSeenMs = obj.optLong("lastSeenMs", 0L)
            )
        }
    }
}
