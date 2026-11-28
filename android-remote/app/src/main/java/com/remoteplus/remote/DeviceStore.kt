package com.remoteplus.remote

import android.content.Context
import org.json.JSONArray

/**
 * Persists known/paired desktop hosts and user pairing preferences in SharedPreferences,
 * allowing instant recognition and probing of previously connected PCs even if mDNS is slow.
 */
class DeviceStore(context: Context) {

    private val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    fun getSavedDevices(): List<RemoteDevice> {
        val raw = prefs.getString(KEY_DEVICES, "[]") ?: "[]"
        val result = mutableListOf<RemoteDevice>()
        try {
            val array = JSONArray(raw)
            for (i in 0 until array.length()) {
                val item = array.optJSONObject(i) ?: continue
                RemoteDevice.fromJson(item, isSaved = true)?.let { result.add(it) }
            }
        } catch (_: Exception) {
            // Reset corrupted storage gracefully on next write
        }
        return result
    }

    fun saveOrUpdate(device: RemoteDevice) {
        val current = getSavedDevices().toMutableList()
        val idx = current.indexOfFirst {
            it.id == device.id || (it.host == device.host && it.port == device.port)
        }
        val toPersist = device.copy(isSaved = true, lastSeenMs = System.currentTimeMillis())
        if (idx >= 0) {
            current[idx] = toPersist
        } else {
            current.add(0, toPersist)
        }
        persistList(current.take(MAX_SAVED_DEVICES))
    }

    fun remove(deviceId: String) {
        val filtered = getSavedDevices().filterNot { it.id == deviceId }
        persistList(filtered)
        if (getLastDeviceId() == deviceId) {
            setLastDeviceId(null)
        }
    }

    fun getLastDeviceId(): String? = prefs.getString(KEY_LAST_DEVICE_ID, null)

    fun setLastDeviceId(deviceId: String?) {
        prefs.edit().putString(KEY_LAST_DEVICE_ID, deviceId).apply()
    }

    fun isAutoConnectEnabled(): Boolean = prefs.getBoolean(KEY_AUTO_CONNECT, true)

    fun setAutoConnectEnabled(enabled: Boolean) {
        prefs.edit().putBoolean(KEY_AUTO_CONNECT, enabled).apply()
    }

    private fun persistList(devices: List<RemoteDevice>) {
        val array = JSONArray()
        devices.forEach { array.put(it.toJson()) }
        prefs.edit().putString(KEY_DEVICES, array.toString()).apply()
    }

    companion object {
        private const val PREFS_NAME = "remoteplus_devices_v1"
        private const val KEY_DEVICES = "saved_devices"
        private const val KEY_LAST_DEVICE_ID = "last_device_id"
        private const val KEY_AUTO_CONNECT = "auto_connect"
        private const val MAX_SAVED_DEVICES = 12
    }
}
