package com.remoteplus.remote

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.Build
import android.os.Bundle
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.speech.RecognizerIntent
import android.view.KeyEvent
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.recyclerview.widget.LinearLayoutManager
import com.remoteplus.remote.databinding.ActivityMainBinding
import org.json.JSONObject
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap

/**
 * Lightweight native Android remote shell combining:
 *  1. An Iriun-style Wi-Fi Device Hub (zero-config mDNS + UDP beacon + saved device probing).
 *  2. A fullscreen WebView hosting the mobile PWA remote with native bridges:
 *     - Native Speech-to-Text (`RecognizerIntent.ACTION_RECOGNIZE_SPEECH`)
 *     - Native Live Virtual Microphone PCM streamer (`AudioRecord` -> `/ws/audio`)
 *     - Hardware volume button intercept (`KEYCODE_VOLUME_UP` / `KEYCODE_VOLUME_DOWN`)
 *     - Screen wake-lock (`FLAG_KEEP_SCREEN_ON`) while controlling a PC.
 */
class MainActivity : AppCompatActivity(),
    NsdDiscoveryHelper.Listener,
    VirtualMicStreamer.Listener,
    RemoteJsBridge.Callbacks {

    private lateinit var binding: ActivityMainBinding
    private lateinit var deviceStore: DeviceStore
    private lateinit var hostProbe: HostProbe
    private lateinit var discoveryHelper: NsdDiscoveryHelper
    private lateinit var micStreamer: VirtualMicStreamer
    private lateinit var deviceAdapter: DeviceAdapter

    private val knownDevices = ConcurrentHashMap<String, RemoteDevice>()
    private var activeDevice: RemoteDevice? = null
    private var inRemoteMode: Boolean = false
    private var hasAttemptedAutoConnect: Boolean = false
    private var pendingLiveMicRate: Int = 48000
    private var lastBackPressMs: Long = 0L

    private val speechLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        if (result.resultCode == Activity.RESULT_OK) {
            val matches = result.data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)
            val spoken = matches?.firstOrNull()?.trim().orEmpty()
            if (spoken.isNotEmpty()) {
                deliverNativeVoiceResult(spoken)
            }
        }
    }

    private val recordAudioPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            activeDevice?.let { micStreamer.start(it, pendingLiveMicRate) }
        } else {
            Toast.makeText(this, R.string.mic_permission_needed, Toast.LENGTH_LONG).show()
            notifyWebMicState("error", getString(R.string.mic_permission_needed))
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        deviceStore = DeviceStore(this)
        hostProbe = HostProbe()
        discoveryHelper = NsdDiscoveryHelper(this, this)
        micStreamer = VirtualMicStreamer(this)

        setupDeviceHubUi()
        setupRemoteWebView()
        setupBackNavigation()

        loadSavedDevicesAndProbe()
    }

    override fun onStart() {
        super.onStart()
        if (!inRemoteMode) {
            startScanning()
        }
    }

    override fun onStop() {
        super.onStop()
        discoveryHelper.stop()
    }

    override fun onDestroy() {
        micStreamer.stop()
        discoveryHelper.destroy()
        hostProbe.shutdown()
        binding.remoteWebView.destroy()
        super.onDestroy()
    }

    // ==================== Hardware Volume Button Intercept ====================

    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        if (inRemoteMode) {
            when (keyCode) {
                KeyEvent.KEYCODE_VOLUME_UP -> {
                    sendKeyToWebRemote("VOLUME_UP")
                    onVibrate(12)
                    return true
                }
                KeyEvent.KEYCODE_VOLUME_DOWN -> {
                    sendKeyToWebRemote("VOLUME_DOWN")
                    onVibrate(12)
                    return true
                }
            }
        }
        return super.onKeyDown(keyCode, event)
    }

    // ==================== Setup UI ====================

    private fun setupDeviceHubUi() {
        deviceAdapter = DeviceAdapter(
            onSelect = { device -> connectToDevice(device, userInitiated = true) },
            onForget = { device -> forgetSavedDevice(device) }
        )

        binding.rvDevices.apply {
            layoutManager = LinearLayoutManager(this@MainActivity)
            adapter = deviceAdapter
        }

        binding.switchAutoConnect.isChecked = deviceStore.isAutoConnectEnabled()
        binding.switchAutoConnect.setOnCheckedChangeListener { _, isChecked ->
            deviceStore.setAutoConnectEnabled(isChecked)
        }

        binding.btnRefresh.setOnClickListener {
            binding.tvManualError.visibility = View.GONE
            refreshScan()
        }

        binding.btnManualConnect.setOnClickListener {
            connectManualInput()
        }

        binding.etManualHost.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_GO || actionId == EditorInfo.IME_ACTION_DONE) {
                connectManualInput()
                true
            } else {
                false
            }
        }

        binding.btnWebRetry.setOnClickListener {
            activeDevice?.let { loadDeviceInWebView(it) }
        }

        binding.btnWebSwitchDevice.setOnClickListener {
            showDeviceHub()
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun setupRemoteWebView() {
        binding.remoteWebView.apply {
            setBackgroundColor(Color.parseColor("#090B10"))
            overScrollMode = View.OVER_SCROLL_NEVER
            isHorizontalScrollBarEnabled = false
            isVerticalScrollBarEnabled = false

            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                databaseEnabled = true
                cacheMode = WebSettings.LOAD_DEFAULT
                mediaPlaybackRequiresUserGesture = false
                setSupportZoom(false)
                builtInZoomControls = false
                displayZoomControls = false
                useWideViewPort = true
                loadWithOverviewMode = true
            }

            addJavascriptInterface(RemoteJsBridge(this@MainActivity), "AndroidBridge")
            webChromeClient = WebChromeClient()

            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    super.onPageFinished(view, url)
                    if (inRemoteMode && binding.webErrorActions.visibility != View.VISIBLE) {
                        binding.webLoadingOverlay.visibility = View.GONE
                    }
                }

                override fun onReceivedError(
                    view: WebView?,
                    request: WebResourceRequest?,
                    error: WebResourceError?
                ) {
                    super.onReceivedError(view, request, error)
                    if (request?.isForMainFrame == true) {
                        val reason = error?.description?.toString().orEmpty().ifBlank {
                            "Unable to reach host over Wi-Fi"
                        }
                        showWebErrorOverlay(reason)
                    }
                }
            }
        }
    }

    private fun setupBackNavigation() {
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (inRemoteMode) {
                    val now = System.currentTimeMillis()
                    if (now - lastBackPressMs < 1600L) {
                        showDeviceHub()
                    } else {
                        lastBackPressMs = now
                        sendKeyToWebRemote("BACK")
                        Toast.makeText(
                            this@MainActivity,
                            "Sent BACK · Press again to switch device",
                            Toast.LENGTH_SHORT
                        ).show()
                    }
                } else {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                }
            }
        })
    }

    // ==================== Wi-Fi Discovery & Device Registry ====================

    private fun loadSavedDevicesAndProbe() {
        val saved = deviceStore.getSavedDevices()
        saved.forEach { dev ->
            knownDevices[dev.id] = dev.copy(isOnline = false, isSaved = true)
        }
        renderDeviceList()
        probeAllSavedDevices()
    }

    private fun startScanning() {
        updateWifiBanner()
        discoveryHelper.start()
        probeAllSavedDevices()
    }

    private fun refreshScan() {
        updateWifiBanner()
        discoveryHelper.triggerBurstScan()
        probeAllSavedDevices()
    }

    private fun probeAllSavedDevices() {
        val snapshot = knownDevices.values.toList()
        for (device in snapshot) {
            hostProbe.probe(
                host = device.host,
                port = device.port,
                discoverySource = if (device.isSaved) "Saved" else device.discoverySource,
                isSaved = device.isSaved
            ) { result ->
                runOnUiThread {
                    when (result) {
                        is HostProbe.Result.Success -> {
                            upsertDevice(result.device.copy(isSaved = device.isSaved))
                        }
                        is HostProbe.Result.Failure -> {
                            if (device.isSaved) {
                                knownDevices[device.id] = device.copy(isOnline = false, latencyMs = null)
                                renderDeviceList()
                            }
                        }
                    }
                }
            }
        }
    }

    private fun upsertDevice(incoming: RemoteDevice) {
        // Merge by stable ID or matching host:port so duplicates never appear
        val existingEntry = knownDevices.entries.firstOrNull { (_, existing) ->
            existing.id == incoming.id || (existing.host == incoming.host && existing.port == incoming.port)
        }
        if (existingEntry != null && existingEntry.key != incoming.id) {
            knownDevices.remove(existingEntry.key)
        }
        val prev = existingEntry?.value
        val merged = incoming.copy(
            isSaved = incoming.isSaved || (prev?.isSaved == true),
            latencyMs = incoming.latencyMs ?: prev?.latencyMs,
            micDevice = incoming.micDevice.ifBlank { prev?.micDevice.orEmpty() },
            sessionType = incoming.sessionType.ifBlank { prev?.sessionType.orEmpty() }
        )
        knownDevices[merged.id] = merged
        renderDeviceList()

        // If discovered without latency info yet, quickly probe /api/info for RTT + mic status
        if (merged.isOnline && merged.latencyMs == null) {
            hostProbe.probe(
                host = merged.host,
                port = merged.port,
                discoverySource = merged.discoverySource,
                isSaved = merged.isSaved
            ) { probeResult ->
                if (probeResult is HostProbe.Result.Success) {
                    runOnUiThread {
                        val enriched = probeResult.device.copy(isSaved = merged.isSaved)
                        knownDevices[enriched.id] = enriched
                        renderDeviceList()
                        maybeAutoConnect(enriched)
                    }
                }
            }
        } else {
            maybeAutoConnect(merged)
        }
    }

    private fun maybeAutoConnect(device: RemoteDevice) {
        if (inRemoteMode || hasAttemptedAutoConnect || !device.isOnline) return
        if (!deviceStore.isAutoConnectEnabled()) return
        val lastId = deviceStore.getLastDeviceId() ?: return
        if (device.id == lastId) {
            hasAttemptedAutoConnect = true
            connectToDevice(device, userInitiated = false)
        }
    }

    private fun renderDeviceList() {
        val sorted = knownDevices.values.sortedWith(
            compareByDescending<RemoteDevice> { it.isOnline }
                .thenBy { it.latencyMs ?: Long.MAX_VALUE }
                .thenByDescending { it.lastSeenMs }
        )
        deviceAdapter.submitList(sorted)

        val onlineCount = sorted.count { it.isOnline }
        binding.tvDeviceCount.text = "$onlineCount online"
        binding.emptyStateCard.visibility = if (sorted.isEmpty()) View.VISIBLE else View.GONE
        binding.rvDevices.visibility = if (sorted.isEmpty()) View.GONE else View.VISIBLE
    }

    private fun forgetSavedDevice(device: RemoteDevice) {
        deviceStore.remove(device.id)
        if (device.isOnline) {
            knownDevices[device.id] = device.copy(isSaved = false)
        } else {
            knownDevices.remove(device.id)
        }
        renderDeviceList()
    }

    private fun connectManualInput() {
        val raw = binding.etManualHost.text?.toString()?.trim().orEmpty()
        if (raw.isEmpty()) {
            showManualError("Enter your PC's IP address (e.g. 192.168.1.42)")
            return
        }

        val cleaned = raw.removePrefix("http://").removePrefix("https://").substringBefore("/")
        val parts = cleaned.split(":")
        val host = parts[0].trim()
        val port = parts.getOrNull(1)?.toIntOrNull() ?: RemoteDevice.DEFAULT_PORT

        binding.tvManualError.visibility = View.GONE
        binding.btnManualConnect.isEnabled = false
        binding.btnManualConnect.text = "…"

        hostProbe.probe(host, port, discoverySource = "Manual", isSaved = true) { result ->
            runOnUiThread {
                binding.btnManualConnect.isEnabled = true
                binding.btnManualConnect.text = getString(R.string.connect)
                when (result) {
                    is HostProbe.Result.Success -> {
                        upsertDevice(result.device)
                        connectToDevice(result.device, userInitiated = true)
                    }
                    is HostProbe.Result.Failure -> {
                        showManualError(result.reason)
                    }
                }
            }
        }
    }

    private fun showManualError(message: String) {
        binding.tvManualError.text = message
        binding.tvManualError.visibility = View.VISIBLE
    }

    private fun updateWifiBanner() {
        val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        val activeNetwork = cm.activeNetwork
        val caps = cm.getNetworkCapabilities(activeNetwork)
        val onWifi = caps?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true ||
            caps?.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) == true

        if (!onWifi) {
            binding.tvWifiStatus.text = getString(R.string.wifi_disconnected)
            binding.scanSpinner.visibility = View.GONE
        } else {
            binding.tvWifiStatus.text = getString(R.string.scanning_wifi)
            binding.scanSpinner.visibility = View.VISIBLE
        }
    }

    // ==================== Connecting / Switching Remote Mode ====================

    private fun connectToDevice(device: RemoteDevice, userInitiated: Boolean) {
        if (!device.isOnline && userInitiated) {
            // Saved offline device tapped -> probe first so user gets immediate feedback
            binding.tvManualError.visibility = View.GONE
            Toast.makeText(this, "Checking ${device.name}…", Toast.LENGTH_SHORT).show()
            hostProbe.probe(device.host, device.port, discoverySource = "Saved", isSaved = true) { res ->
                runOnUiThread {
                    when (res) {
                        is HostProbe.Result.Success -> {
                            upsertDevice(res.device)
                            enterRemoteMode(res.device)
                        }
                        is HostProbe.Result.Failure -> {
                            Toast.makeText(this, res.reason, Toast.LENGTH_LONG).show()
                        }
                    }
                }
            }
            return
        }
        enterRemoteMode(device)
    }

    private fun enterRemoteMode(device: RemoteDevice) {
        activeDevice = device.copy(isSaved = true)
        deviceStore.saveOrUpdate(device)
        deviceStore.setLastDeviceId(device.id)

        inRemoteMode = true
        discoveryHelper.stop()
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        // Switch into immersive sensor-landscape for maximum Keyboard Emulator + Touchpad room
        requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
        setImmersiveSystemBars(hidden = true)

        binding.deviceHubContainer.visibility = View.GONE
        binding.remoteWebContainer.visibility = View.VISIBLE
        loadDeviceInWebView(device)
    }

    private fun loadDeviceInWebView(device: RemoteDevice) {
        binding.webLoadingOverlay.visibility = View.VISIBLE
        binding.webLoadingSpinner.visibility = View.VISIBLE
        binding.webErrorActions.visibility = View.GONE
        binding.tvWebOverlayTitle.text = getString(R.string.connecting_to, device.name)
        binding.tvWebOverlayDetail.text = device.baseUrl

        binding.remoteWebView.loadUrl("${device.baseUrl}/?client=android")
    }

    private fun showWebErrorOverlay(detail: String) {
        binding.webLoadingOverlay.visibility = View.VISIBLE
        binding.webLoadingSpinner.visibility = View.GONE
        binding.webErrorActions.visibility = View.VISIBLE
        binding.tvWebOverlayTitle.text = getString(R.string.connection_lost_title)
        binding.tvWebOverlayDetail.text = detail
    }

    private fun showDeviceHub() {
        micStreamer.stop()
        inRemoteMode = false
        hasAttemptedAutoConnect = true // Don't immediately auto-jump back after user asked to switch
        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        // Restore natural orientation and system bars for the Device Hub
        setImmersiveSystemBars(hidden = false)
        requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED

        binding.remoteWebView.loadUrl("about:blank")
        binding.remoteWebContainer.visibility = View.GONE
        binding.deviceHubContainer.visibility = View.VISIBLE
        startScanning()
    }

    private fun setImmersiveSystemBars(hidden: Boolean) {
        val controller = WindowCompat.getInsetsController(window, binding.root)
        if (hidden) {
            controller.systemBarsBehavior =
                WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            controller.hide(WindowInsetsCompat.Type.systemBars())
        } else {
            controller.show(WindowInsetsCompat.Type.systemBars())
        }
    }

    // ==================== NsdDiscoveryHelper.Listener ====================

    override fun onDeviceDiscovered(device: RemoteDevice) {
        runOnUiThread {
            upsertDevice(device)
        }
    }

    override fun onDeviceLost(serviceName: String) {
        runOnUiThread {
            val match = knownDevices.values.firstOrNull {
                serviceName.contains(it.name, ignoreCase = true)
            }
            if (match != null) {
                if (match.isSaved) {
                    knownDevices[match.id] = match.copy(isOnline = false, latencyMs = null)
                } else {
                    knownDevices.remove(match.id)
                }
                renderDeviceList()
            }
        }
    }

    override fun onDiscoveryStateChanged(scanning: Boolean, message: String) {
        runOnUiThread {
            binding.tvWifiStatus.text = message
            binding.scanSpinner.visibility = if (scanning) View.VISIBLE else View.GONE
        }
    }

    // ==================== VirtualMicStreamer.Listener ====================

    override fun onStateChanged(state: String, detail: String) {
        runOnUiThread {
            notifyWebMicState(state, detail)
        }
    }

    override fun onAudioLevel(level: Float) {
        runOnUiThread {
            if (inRemoteMode) {
                val clamped = String.format(Locale.US, "%.3f", level.coerceIn(0f, 1f))
                binding.remoteWebView.evaluateJavascript(
                    "window.onNativeMicLevel && window.onNativeMicLevel($clamped);",
                    null
                )
            }
        }
    }

    // ==================== RemoteJsBridge.Callbacks ====================

    override fun onStartVoiceInput() {
        runOnUiThread {
            val hostLabel = activeDevice?.name ?: "PC"
            val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(
                    RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                    RecognizerIntent.LANGUAGE_MODEL_FREE_FORM
                )
                putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.getDefault())
                putExtra(RecognizerIntent.EXTRA_PROMPT, getString(R.string.voice_prompt, hostLabel))
            }
            try {
                speechLauncher.launch(intent)
            } catch (_: Exception) {
                Toast.makeText(
                    this,
                    "No speech recognition service installed on this device",
                    Toast.LENGTH_LONG
                ).show()
            }
        }
    }

    override fun onStartLiveMic(sampleRate: Int) {
        runOnUiThread {
            val device = activeDevice ?: return@runOnUiThread
            pendingLiveMicRate = if (sampleRate > 0) sampleRate else 48000
            val granted = ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.RECORD_AUDIO
            ) == PackageManager.PERMISSION_GRANTED

            if (granted) {
                micStreamer.start(device, pendingLiveMicRate)
            } else {
                recordAudioPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO)
            }
        }
    }

    override fun onStopLiveMic() {
        runOnUiThread {
            micStreamer.stop()
        }
    }

    override fun onSetLiveMicGain(gain: Float) {
        micStreamer.setGain(gain)
    }

    override fun onSetLiveMicMuted(muted: Boolean) {
        micStreamer.setMuted(muted)
    }

    override fun isLiveMicActive(): Boolean = micStreamer.isActive()

    override fun onOpenDevicePicker() {
        runOnUiThread {
            showDeviceHub()
        }
    }

    override fun onVibrate(durationMs: Int) {
        try {
            val effect = VibrationEffect.createOneShot(
                durationMs.toLong(),
                VibrationEffect.DEFAULT_AMPLITUDE
            )
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                val vm = getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as VibratorManager
                vm.defaultVibrator.vibrate(effect)
            } else {
                @Suppress("DEPRECATION")
                val vibrator = getSystemService(Context.VIBRATOR_SERVICE) as Vibrator
                vibrator.vibrate(effect)
            }
        } catch (_: Exception) {
        }
    }

    override fun getConnectedHostJson(): String {
        return activeDevice?.toJson()?.toString() ?: "{}"
    }

    // ==================== WebView JS Dispatch Helpers ====================

    private fun sendKeyToWebRemote(code: String) {
        val quoted = JSONObject.quote(code)
        binding.remoteWebView.evaluateJavascript(
            "window.sendRemoteKey && window.sendRemoteKey($quoted);",
            null
        )
    }

    private fun deliverNativeVoiceResult(spokenText: String) {
        val quoted = JSONObject.quote(spokenText)
        binding.remoteWebView.evaluateJavascript(
            "window.onNativeVoiceResult && window.onNativeVoiceResult($quoted);",
            null
        )
    }

    private fun notifyWebMicState(state: String, detail: String) {
        if (!inRemoteMode) return
        val qState = JSONObject.quote(state)
        val qDetail = JSONObject.quote(detail)
        binding.remoteWebView.evaluateJavascript(
            "window.onNativeMicState && window.onNativeMicState($qState, $qDetail);",
            null
        )
    }
}
