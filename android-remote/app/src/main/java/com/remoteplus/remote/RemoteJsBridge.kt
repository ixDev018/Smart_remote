package com.remoteplus.remote

import android.os.Build
import android.webkit.JavascriptInterface

/**
 * Exposes native Android hardware capabilities to the embedded PWA Remote UI
 * via `window.AndroidBridge`:
 *  - Native Speech-to-Text dictation (works over local HTTP without HTTPS warnings)
 *  - Live Virtual Microphone PCM audio streaming over Wi-Fi
 *  - Native haptic feedback & Wi-Fi Device Hub switching
 */
class RemoteJsBridge(
    private val callbacks: Callbacks
) {

    interface Callbacks {
        fun onStartVoiceInput()
        fun onStartLiveMic(sampleRate: Int)
        fun onStopLiveMic()
        fun onSetLiveMicGain(gain: Float)
        fun onSetLiveMicMuted(muted: Boolean)
        fun isLiveMicActive(): Boolean
        fun onOpenDevicePicker()
        fun onVibrate(durationMs: Int)
        fun getConnectedHostJson(): String
    }

    @JavascriptInterface
    fun isNativeApp(): Boolean = true

    @JavascriptInterface
    fun getClientName(): String {
        val manufacturer = Build.MANUFACTURER.orEmpty().trim()
        val model = Build.MODEL.orEmpty().trim()
        return if (model.startsWith(manufacturer, ignoreCase = true)) {
            model
        } else {
            "$manufacturer $model".trim()
        }.ifBlank { "Android Phone" }
    }

    @JavascriptInterface
    fun startVoiceInput() {
        callbacks.onStartVoiceInput()
    }

    @JavascriptInterface
    fun startLiveMic(sampleRate: Int) {
        callbacks.onStartLiveMic(sampleRate)
    }

    @JavascriptInterface
    fun stopLiveMic() {
        callbacks.onStopLiveMic()
    }

    @JavascriptInterface
    fun setLiveMicGain(gain: Float) {
        callbacks.onSetLiveMicGain(gain)
    }

    @JavascriptInterface
    fun setLiveMicMuted(muted: Boolean) {
        callbacks.onSetLiveMicMuted(muted)
    }

    @JavascriptInterface
    fun isLiveMicActive(): Boolean = callbacks.isLiveMicActive()

    @JavascriptInterface
    fun openDevicePicker() {
        callbacks.onOpenDevicePicker()
    }

    @JavascriptInterface
    fun vibrate(durationMs: Int) {
        callbacks.onVibrate(durationMs.coerceIn(5, 100))
    }

    @JavascriptInterface
    fun getConnectedHostInfo(): String = callbacks.getConnectedHostJson()
}
