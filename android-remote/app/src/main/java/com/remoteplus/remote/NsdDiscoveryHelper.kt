package com.remoteplus.remote

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.util.Log
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.NetworkInterface
import java.net.SocketTimeoutException
import java.nio.charset.StandardCharsets
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Dual-engine zero-config Wi-Fi device discovery helper:
 *  1. Android NsdManager (mDNS / Zeroconf) for `_linuxtv._tcp.` with WifiManager.MulticastLock
 *     (supports both API 34+ registerServiceInfoCallback and API 26-33 queued resolveService).
 *  2. UDP subnet broadcast beacon on port 8766 as a fast fallback for routers that throttle mDNS
 *     (mirrors the instant LAN discovery feel of Iriun Webcam).
 */
class NsdDiscoveryHelper(
    context: Context,
    private val listener: Listener
) {

    interface Listener {
        fun onDeviceDiscovered(device: RemoteDevice)
        fun onDeviceLost(serviceName: String)
        fun onDiscoveryStateChanged(scanning: Boolean, message: String)
    }

    private val appContext = context.applicationContext
    private val nsdManager = appContext.getSystemService(Context.NSD_SERVICE) as NsdManager
    private val wifiManager = appContext.getSystemService(Context.WIFI_SERVICE) as WifiManager

    private var multicastLock: WifiManager.MulticastLock? = null
    private var discoveryListener: NsdManager.DiscoveryListener? = null
    private val running = AtomicBoolean(false)

    // API 34+ active ServiceInfoCallbacks keyed by serviceName
    private val serviceInfoCallbacks = ConcurrentHashMap<String, Any>()

    // API < 34 serialized resolve queue (prevents FAILURE_ALREADY_ACTIVE)
    private val legacyResolveQueue = ConcurrentLinkedQueue<NsdServiceInfo>()
    private val legacyResolveBusy = AtomicBoolean(false)

    private val callbackExecutor: ExecutorService = Executors.newSingleThreadExecutor()
    private val udpScheduler: ScheduledExecutorService = Executors.newSingleThreadScheduledExecutor()
    private var udpTask: ScheduledFuture<*>? = null

    fun start() {
        if (!running.compareAndSet(false, true)) return
        acquireMulticastLock()
        startMdnsDiscovery()
        startUdpBeaconLoop()
    }

    fun triggerBurstScan() {
        if (!running.get()) {
            start()
            return
        }
        // Immediately fire a UDP discovery broadcast burst without restarting NsdManager
        udpScheduler.execute { runUdpDiscoveryBurst() }
    }

    fun stop() {
        if (!running.compareAndSet(true, false)) return
        stopUdpBeaconLoop()
        stopMdnsDiscovery()
        releaseMulticastLock()
        listener.onDiscoveryStateChanged(false, "Discovery paused")
    }

    fun destroy() {
        stop()
        callbackExecutor.shutdownNow()
        udpScheduler.shutdownNow()
    }

    private fun acquireMulticastLock() {
        try {
            if (multicastLock == null) {
                multicastLock = wifiManager.createMulticastLock("RemotePlusMdnsLock").apply {
                    setReferenceCounted(false)
                }
            }
            if (multicastLock?.isHeld == false) {
                multicastLock?.acquire()
            }
        } catch (e: Exception) {
            Log.w(TAG, "Unable to acquire MulticastLock: ${e.message}")
        }
    }

    private fun releaseMulticastLock() {
        try {
            if (multicastLock?.isHeld == true) {
                multicastLock?.release()
            }
        } catch (e: Exception) {
            Log.w(TAG, "Unable to release MulticastLock: ${e.message}")
        }
    }

    private fun startMdnsDiscovery() {
        val dListener = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(regType: String) {
                Log.d(TAG, "mDNS discovery started for $regType")
                listener.onDiscoveryStateChanged(true, "Scanning local Wi-Fi (mDNS + LAN)…")
            }

            override fun onServiceFound(serviceInfo: NsdServiceInfo) {
                if (!serviceInfo.serviceType.contains("_linuxtv")) return
                Log.d(TAG, "mDNS service found: ${serviceInfo.serviceName}")
                resolveServiceCompat(serviceInfo)
            }

            override fun onServiceLost(serviceInfo: NsdServiceInfo) {
                Log.d(TAG, "mDNS service lost: ${serviceInfo.serviceName}")
                unregisterCallbackIfPresent(serviceInfo.serviceName)
                listener.onDeviceLost(serviceInfo.serviceName)
            }

            override fun onDiscoveryStopped(serviceType: String) {
                Log.d(TAG, "mDNS discovery stopped")
            }

            override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
                Log.w(TAG, "mDNS start failed (code=$errorCode), continuing with UDP scan")
                listener.onDiscoveryStateChanged(true, "Scanning local Wi-Fi (LAN beacon)…")
            }

            override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) {
                Log.w(TAG, "mDNS stop failed (code=$errorCode)")
            }
        }

        discoveryListener = dListener
        try {
            nsdManager.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, dListener)
        } catch (e: Exception) {
            Log.w(TAG, "discoverServices threw: ${e.message}")
            listener.onDiscoveryStateChanged(true, "Scanning local Wi-Fi (LAN beacon)…")
        }
    }

    private fun stopMdnsDiscovery() {
        discoveryListener?.let {
            try {
                nsdManager.stopServiceDiscovery(it)
            } catch (_: Exception) {
            }
        }
        discoveryListener = null
        legacyResolveQueue.clear()
        legacyResolveBusy.set(false)

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            serviceInfoCallbacks.values.forEach { cb ->
                try {
                    @Suppress("UNCHECKED_CAST")
                    nsdManager.unregisterServiceInfoCallback(cb as NsdManager.ServiceInfoCallback)
                } catch (_: Exception) {
                }
            }
        }
        serviceInfoCallbacks.clear()
    }

    private fun unregisterCallbackIfPresent(serviceName: String) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            val cb = serviceInfoCallbacks.remove(serviceName) as? NsdManager.ServiceInfoCallback
            if (cb != null) {
                try {
                    nsdManager.unregisterServiceInfoCallback(cb)
                } catch (_: Exception) {
                }
            }
        }
    }

    private fun resolveServiceCompat(serviceInfo: NsdServiceInfo) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            val key = serviceInfo.serviceName
            if (serviceInfoCallbacks.containsKey(key)) return

            val cb = object : NsdManager.ServiceInfoCallback {
                override fun onServiceInfoCallbackRegistrationFailed(errorCode: Int) {
                    serviceInfoCallbacks.remove(key)
                }

                override fun onServiceUpdated(resolved: NsdServiceInfo) {
                    val ipv4 = resolved.hostAddresses.firstOrNull { it is Inet4Address }?.hostAddress
                        ?: resolved.hostAddresses.firstOrNull()?.hostAddress
                        ?: return
                    emitMdnsDevice(resolved, ipv4)
                }

                override fun onServiceLost() {
                    serviceInfoCallbacks.remove(key)
                    listener.onDeviceLost(key)
                }

                override fun onServiceInfoCallbackUnregistered() {
                    serviceInfoCallbacks.remove(key)
                }
            }

            serviceInfoCallbacks[key] = cb
            try {
                nsdManager.registerServiceInfoCallback(serviceInfo, callbackExecutor, cb)
            } catch (e: Exception) {
                serviceInfoCallbacks.remove(key)
                Log.w(TAG, "registerServiceInfoCallback failed: ${e.message}")
            }
        } else {
            legacyResolveQueue.offer(serviceInfo)
            drainLegacyResolveQueue()
        }
    }

    @Suppress("DEPRECATION")
    private fun drainLegacyResolveQueue() {
        if (!running.get()) return
        if (!legacyResolveBusy.compareAndSet(false, true)) return

        val next = legacyResolveQueue.poll()
        if (next == null) {
            legacyResolveBusy.set(false)
            return
        }

        try {
            nsdManager.resolveService(next, object : NsdManager.ResolveListener {
                override fun onResolveFailed(serviceInfo: NsdServiceInfo, errorCode: Int) {
                    Log.w(TAG, "Legacy mDNS resolve failed (${serviceInfo.serviceName}, code=$errorCode)")
                    legacyResolveBusy.set(false)
                    drainLegacyResolveQueue()
                }

                override fun onServiceResolved(resolved: NsdServiceInfo) {
                    val host = resolved.host?.hostAddress
                    if (!host.isNullOrBlank()) {
                        emitMdnsDevice(resolved, host)
                    }
                    legacyResolveBusy.set(false)
                    drainLegacyResolveQueue()
                }
            })
        } catch (e: Exception) {
            Log.w(TAG, "resolveService exception: ${e.message}")
            legacyResolveBusy.set(false)
            drainLegacyResolveQueue()
        }
    }

    private fun emitMdnsDevice(resolved: NsdServiceInfo, ip: String) {
        val attrs = resolved.attributes
        fun txt(key: String): String {
            val bytes = attrs[key] ?: return ""
            return String(bytes, StandardCharsets.UTF_8).trim()
        }

        val port = if (resolved.port > 0) resolved.port else RemoteDevice.DEFAULT_PORT
        val id = txt("id").ifBlank { "$ip:$port" }
        val friendlyName = txt("name").ifBlank {
            resolved.serviceName.removePrefix("RemotePlus-").ifBlank { ip }
        }
        val device = RemoteDevice(
            id = id,
            name = friendlyName,
            host = ip,
            port = port,
            os = txt("os").ifBlank { "Desktop" },
            sessionType = txt("session"),
            micReady = txt("mic") == "1" || txt("mic").equals("true", ignoreCase = true),
            isOnline = true,
            discoverySource = "mDNS",
            lastSeenMs = System.currentTimeMillis()
        )
        listener.onDeviceDiscovered(device)
    }

    // ==================== UDP Broadcast Beacon Engine ====================

    private fun startUdpBeaconLoop() {
        stopUdpBeaconLoop()
        udpTask = udpScheduler.scheduleWithFixedDelay(
            { runUdpDiscoveryBurst() },
            0L,
            UDP_INTERVAL_SECONDS,
            TimeUnit.SECONDS
        )
    }

    private fun stopUdpBeaconLoop() {
        udpTask?.cancel(true)
        udpTask = null
    }

    private fun runUdpDiscoveryBurst() {
        if (!running.get()) return
        var socket: DatagramSocket? = null
        try {
            socket = DatagramSocket().apply {
                broadcast = true
                soTimeout = 900
            }

            val payload = JSONObject().apply {
                put("discover", "remoteplus")
                put("client", "${Build.MANUFACTURER} ${Build.MODEL}".trim())
            }.toString().toByteArray(StandardCharsets.UTF_8)

            val targets = collectBroadcastAddresses()
            for (addr in targets) {
                try {
                    val pkt = DatagramPacket(payload, payload.size, addr, RemoteDevice.UDP_DISCOVERY_PORT)
                    socket.send(pkt)
                } catch (_: Exception) {
                }
            }

            val deadline = System.currentTimeMillis() + 1200L
            val buf = ByteArray(2048)
            while (running.get() && System.currentTimeMillis() < deadline) {
                val reply = DatagramPacket(buf, buf.size)
                try {
                    socket.receive(reply)
                    val text = String(reply.data, 0, reply.length, StandardCharsets.UTF_8)
                    val json = JSONObject(text)
                    if (json.optString("service") != "remoteplus") continue

                    val ip = json.optString("ip").ifBlank { reply.address?.hostAddress.orEmpty() }
                    if (ip.isBlank()) continue
                    val port = json.optInt("port", RemoteDevice.DEFAULT_PORT)
                    val device = RemoteDevice(
                        id = json.optString("id", "$ip:$port").ifBlank { "$ip:$port" },
                        name = json.optString("name", ip).ifBlank { ip },
                        host = ip,
                        port = port,
                        os = json.optString("os", "Desktop"),
                        sessionType = json.optString("session_type", ""),
                        micReady = json.optBoolean("mic_ready", false),
                        micDevice = json.optString("mic_device", ""),
                        isOnline = true,
                        discoverySource = "Wi-Fi",
                        lastSeenMs = System.currentTimeMillis()
                    )
                    listener.onDeviceDiscovered(device)
                } catch (_: SocketTimeoutException) {
                    break
                } catch (_: Exception) {
                    // Ignore malformed UDP packets on LAN
                }
            }
        } catch (e: Exception) {
            Log.d(TAG, "UDP discovery burst skipped: ${e.message}")
        } finally {
            try {
                socket?.close()
            } catch (_: Exception) {
            }
        }
    }

    private fun collectBroadcastAddresses(): List<InetAddress> {
        val addresses = linkedSetOf<InetAddress>()
        try {
            val interfaces = NetworkInterface.getNetworkInterfaces()
            while (interfaces.hasMoreElements()) {
                val iface = interfaces.nextElement()
                if (!iface.isUp || iface.isLoopback) continue
                for (ifaceAddr in iface.interfaceAddresses) {
                    val bcast = ifaceAddr.broadcast
                    if (bcast is Inet4Address) {
                        addresses.add(bcast)
                    }
                }
            }
        } catch (_: Exception) {
        }
        try {
            addresses.add(InetAddress.getByName("255.255.255.255"))
        } catch (_: Exception) {
        }
        return addresses.toList()
    }

    companion object {
        private const val TAG = "NsdDiscoveryHelper"
        const val SERVICE_TYPE = "_linuxtv._tcp."
        private const val UDP_INTERVAL_SECONDS = 3L
    }
}
