package com.remoteplus.remote

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import android.net.Uri
import android.os.Build
import android.os.SystemClock
import android.util.Log
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.sqrt

/**
 * Streams real-time low-latency 16-bit PCM mono audio from the Android phone microphone
 * over Wi-Fi to the PC host's `/ws/audio` WebSocket endpoint (Iriun / WO Mic style).
 */
class VirtualMicStreamer(
    private val listener: Listener
) {

    interface Listener {
        fun onStateChanged(state: String, detail: String)
        fun onAudioLevel(level: Float)
    }

    private val client = OkHttpClient.Builder()
        .connectTimeout(3, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(15, TimeUnit.SECONDS)
        .build()

    private val active = AtomicBoolean(false)
    @Volatile
    private var gain: Float = 1.0f
    @Volatile
    private var muted: Boolean = false

    private var webSocket: WebSocket? = null
    private var captureThread: Thread? = null
    private var audioRecord: AudioRecord? = null
    private var echoCanceler: AcousticEchoCanceler? = null
    private var noiseSuppressor: NoiseSuppressor? = null

    fun isActive(): Boolean = active.get()

    fun setGain(newGain: Float) {
        gain = newGain.coerceIn(0.0f, 3.0f)
    }

    fun setMuted(isMuted: Boolean) {
        muted = isMuted
        if (active.get()) {
            listener.onStateChanged(
                if (isMuted) "muted" else "streaming",
                if (isMuted) "Live Mic muted" else "Live Mic streaming"
            )
        }
    }

    @SuppressLint("MissingPermission")
    fun start(device: RemoteDevice, requestedRate: Int = 48000) {
        if (!active.compareAndSet(false, true)) return

        val sampleRate = pickSupportedSampleRate(requestedRate)
        if (sampleRate == null) {
            active.set(false)
            listener.onStateChanged("error", "Phone microphone failed to initialize")
            return
        }

        val recorder = createAudioRecord(sampleRate)
        if (recorder == null) {
            active.set(false)
            listener.onStateChanged("error", "Unable to open Android AudioRecord")
            return
        }
        audioRecord = recorder
        attachAudioEffects(recorder.audioSessionId)

        val clientLabel = Uri.encode("${Build.MANUFACTURER} ${Build.MODEL}".trim())
        val wsUrl = "${device.audioWsUrl}?rate=$sampleRate&channels=1&format=pcm_s16le&client=$clientLabel"

        listener.onStateChanged("connecting", "Connecting virtual mic ($sampleRate Hz)…")

        val request = Request.Builder().url(wsUrl).build()
        webSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(ws: WebSocket, response: Response) {
                if (!active.get()) {
                    ws.close(1000, "Cancelled")
                    return
                }
                listener.onStateChanged(
                    if (muted) "muted" else "streaming",
                    "Streaming ${sampleRate / 1000} kHz PCM to ${device.name}"
                )
                startCaptureLoop(ws, recorder, sampleRate)
            }

            override fun onMessage(ws: WebSocket, text: String) {
                try {
                    val json = JSONObject(text)
                    val type = json.optString("type")
                    when (type) {
                        "ready" -> {
                            val devName = json.optString("device", device.name)
                            listener.onStateChanged(
                                if (muted) "muted" else "streaming",
                                "Live -> $devName"
                            )
                        }
                        "error" -> {
                            val msg = json.optString("message", "PC virtual mic error")
                            listener.onStateChanged("error", msg)
                            stop()
                        }
                    }
                } catch (_: Exception) {
                }
            }

            override fun onClosing(ws: WebSocket, code: Int, reason: String) {
                ws.close(1000, null)
                if (active.get()) {
                    stop("Virtual mic closed by host")
                }
            }

            override fun onFailure(ws: WebSocket, t: Throwable, response: Response?) {
                if (active.get()) {
                    stop("Virtual mic stream error: ${t.message ?: "disconnected"}")
                }
            }
        })
    }

    fun stop(reason: String = "Live Mic off") {
        val wasActive = active.getAndSet(false)
        try {
            audioRecord?.let { rec ->
                if (rec.recordingState == AudioRecord.RECORDSTATE_RECORDING) {
                    rec.stop()
                }
                rec.release()
            }
        } catch (_: Exception) {
        }
        audioRecord = null

        try {
            echoCanceler?.release()
        } catch (_: Exception) {
        }
        echoCanceler = null

        try {
            noiseSuppressor?.release()
        } catch (_: Exception) {
        }
        noiseSuppressor = null

        try {
            webSocket?.close(1000, "Stopped")
        } catch (_: Exception) {
        }
        webSocket = null

        captureThread?.interrupt()
        captureThread = null

        listener.onAudioLevel(0f)
        if (wasActive) {
            listener.onStateChanged("idle", reason)
        }
    }

    private fun startCaptureLoop(ws: WebSocket, recorder: AudioRecord, sampleRate: Int) {
        // 20 ms chunks -> low latency & clean network packet size (960 samples @ 48 kHz = 1920 bytes)
        val frameSamples = (sampleRate / 50).coerceAtLeast(320)
        val shortBuffer = ShortArray(frameSamples)
        val byteBuffer = ByteArray(frameSamples * 2)

        val thread = Thread({
            try {
                recorder.startRecording()
            } catch (e: Exception) {
                Log.e(TAG, "AudioRecord startRecording failed", e)
                stop("Could not start microphone capture")
                return@Thread
            }

            var lastMeterEmit = 0L
            while (active.get() && !Thread.currentThread().isInterrupted) {
                val read = recorder.read(shortBuffer, 0, shortBuffer.size)
                if (read <= 0) continue

                val isMuted = muted
                val currentGain = gain
                var sumSq = 0.0

                val bb = ByteBuffer.wrap(byteBuffer, 0, read * 2).order(ByteOrder.LITTLE_ENDIAN)
                if (isMuted) {
                    for (i in 0 until read) {
                        bb.putShort(0)
                    }
                } else {
                    for (i in 0 until read) {
                        val scaled = (shortBuffer[i] * currentGain).toInt()
                            .coerceIn(Short.MIN_VALUE.toInt(), Short.MAX_VALUE.toInt())
                        val sample = scaled.toShort()
                        bb.putShort(sample)
                        val norm = sample / 32768.0
                        sumSq += norm * norm
                    }
                }

                // Backpressure safeguard: drop frame if Wi-Fi queue exceeds ~300ms of PCM
                if (ws.queueSize() < frameSamples * 2L * 15L) {
                    ws.send(byteBuffer.toByteString(0, read * 2))
                }

                val now = SystemClock.elapsedRealtime()
                if (now - lastMeterEmit >= 65L) {
                    lastMeterEmit = now
                    val rms = if (isMuted) 0f else (sqrt(sumSq / read).toFloat() * 3.5f).coerceIn(0f, 1f)
                    listener.onAudioLevel(rms)
                }
            }
        }, "RemotePlus-MicCapture").apply {
            priority = Thread.MAX_PRIORITY
        }

        captureThread = thread
        thread.start()
    }

    private fun pickSupportedSampleRate(preferred: Int): Int? {
        val candidates = listOf(preferred, 48000, 16000, 44100).distinct()
        for (rate in candidates) {
            val minBuf = AudioRecord.getMinBufferSize(
                rate,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT
            )
            if (minBuf > 0) return rate
        }
        return null
    }

    @SuppressLint("MissingPermission")
    private fun createAudioRecord(sampleRate: Int): AudioRecord? {
        val minBuf = AudioRecord.getMinBufferSize(
            sampleRate,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT
        )
        if (minBuf <= 0) return null
        val bufferSize = (minBuf * 2).coerceAtLeast((sampleRate / 50) * 4)

        val sources = listOf(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION,
            MediaRecorder.AudioSource.MIC
        )
        for (source in sources) {
            try {
                val rec = AudioRecord(
                    source,
                    sampleRate,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    bufferSize
                )
                if (rec.state == AudioRecord.STATE_INITIALIZED) {
                    return rec
                }
                rec.release()
            } catch (e: Exception) {
                Log.w(TAG, "AudioRecord source $source failed: ${e.message}")
            }
        }
        return null
    }

    private fun attachAudioEffects(audioSessionId: Int) {
        try {
            if (AcousticEchoCanceler.isAvailable()) {
                echoCanceler = AcousticEchoCanceler.create(audioSessionId)?.apply { enabled = true }
            }
            if (NoiseSuppressor.isAvailable()) {
                noiseSuppressor = NoiseSuppressor.create(audioSessionId)?.apply { enabled = true }
            }
        } catch (_: Exception) {
        }
    }

    companion object {
        private const val TAG = "VirtualMicStreamer"
    }
}
