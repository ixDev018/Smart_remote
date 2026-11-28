(() => {
  "use strict";

  const hasAndroidBridge = () =>
    typeof window.AndroidBridge !== "undefined" && window.AndroidBridge !== null;

  // ==================== PERSISTED PREFERENCES ====================
  const prefs = {
    sensitivity: parseFloat(localStorage.getItem("rp_sensitivity") || "1.6"),
    scrollSpeed: parseFloat(localStorage.getItem("rp_scroll_speed") || "1.0"),
    naturalScroll: localStorage.getItem("rp_natural_scroll") !== "false",
    autoEnterDictation: localStorage.getItem("rp_auto_enter_dict") === "true",
    micGain: parseFloat(localStorage.getItem("rp_mic_gain") || "1.0"),
    swapSides: localStorage.getItem("rp_swap_sides") === "true",
    deckMode: localStorage.getItem("rp_deck_mode") || "split",
  };

  // ==================== DOM REFERENCES ====================
  const $ = (id) => document.getElementById(id);

  const connDot = $("connDot");
  const hostNameEl = $("hostName");
  const hostSubEl = $("hostSub");
  const btnSwitchDevice = $("btnSwitchDevice");
  const btnSwapSides = $("btnSwapSides");
  const btnQuickIme = $("btnQuickIme");
  const btnQuickDictate = $("btnQuickDictate");
  const btnHeaderMic = $("btnHeaderMic");
  const headerMicLabel = $("headerMicLabel");
  const btnFullscreen = $("btnFullscreen");
  const btnSettingsToggle = $("btnSettingsToggle");
  const btnHintLandscape = $("btnHintLandscape");
  const offlineBanner = $("offlineBanner");
  const btnReconnectNow = $("btnReconnectNow");
  const landscapeGate = $("landscapeGate");
  const gateTapArea = $("gateTapArea");
  const gateStatusMsg = $("gateStatusMsg");
  const btnGateSkip = $("btnGateSkip");
  const toastEl = $("toast");

  const imeOverlay = $("imeOverlay");
  const btnImeModeLive = $("btnImeModeLive");
  const btnImeModeCompose = $("btnImeModeCompose");
  const imeLiveRow = $("imeLiveRow");
  const imeComposeRow = $("imeComposeRow");
  const imeLiveInput = $("imeLiveInput");
  const imeComposeInput = $("imeComposeInput");

  const settingsPopover = $("settingsPopover");
  const sensitivitySlider = $("sensitivitySlider");
  const sensitivityVal = $("sensitivityVal");
  const scrollSpeedSlider = $("scrollSpeedSlider");
  const scrollSpeedVal = $("scrollSpeedVal");
  const naturalScrollToggle = $("naturalScrollToggle");
  const autoEnterDictation = $("autoEnterDictation");
  const swapSidesToggle = $("swapSidesToggle");

  const deckWorkspace = $("deckWorkspace");
  const deckTvMic = $("deckTvMic");
  const keyboardGrid = $("keyboardGrid");
  const touchpad = $("touchpad");
  const touchGlow = $("touchGlow");
  const dragBadge = $("dragBadge");

  const btnLiveMicToggle = $("btnLiveMicToggle");
  const micOrbLabel = $("micOrbLabel");
  const liveMicStatus = $("liveMicStatus");
  const pcMicBadge = $("pcMicBadge");
  const vuBarFill = $("vuBarFill");
  const btnLiveMicMute = $("btnLiveMicMute");
  const micGainSlider = $("micGainSlider");
  const micGainVal = $("micGainVal");
  const micHintNote = $("micHintNote");
  const httpsMicBanner = $("httpsMicBanner");
  const btnOpenHttps = $("btnOpenHttps");
  const pcAudioDeviceSelect = $("pcAudioDeviceSelect");
  const btnVerifyPcMic = $("btnVerifyPcMic");
  const btnTestPcTone = $("btnTestPcTone");
  const lastDictationBox = $("lastDictationBox");
  const lastDictationText = $("lastDictationText");
  const appLauncherBar = $("appLauncherBar");
  const quickUrlInput = $("quickUrlInput");
  const btnQuickUrlGo = $("btnQuickUrlGo");
  const btnAddApp = $("btnAddApp");
  const btnEditApps = $("btnEditApps");
  const appEditorDrawer = $("appEditorDrawer");
  const appEditorTitle = $("appEditorTitle");
  const appEditName = $("appEditName");
  const appEditUrl = $("appEditUrl");
  const btnAppDelete = $("btnAppDelete");
  const btnAppSave = $("btnAppSave");
  const btnAppSaveAndGo = $("btnAppSaveAndGo");
  const btnAppCancel = $("btnAppCancel");
  const btnAppEditorClose = $("btnAppEditorClose");

  // ==================== STATE ====================
  let ws = null;
  let reconnectTimer = null;
  let pingTimer = null;
  let lastRttMs = null;
  let hostInfo = { name: window.location.hostname || "Desktop", os: "", mic_ready: false, mic_device: "" };
  let lastDictatedPhrase = "";
  let currentApps = [];
  let appsEditMode = false;
  let editingAppIndex = null; // null = adding new app, number = editing existing index

  // Live Mic State
  let liveMicState = "idle";
  let liveMicMuted = false;
  let webAudioCtx = null;
  let webMediaStream = null;
  let webAudioNode = null;
  let webAudioWs = null;

  // ==================== HAPTICS & TOAST ====================
  function haptic(ms = 12) {
    try {
      if (hasAndroidBridge() && typeof window.AndroidBridge.vibrate === "function") {
        window.AndroidBridge.vibrate(ms);
      } else if (navigator.vibrate) {
        navigator.vibrate(ms);
      }
    } catch (_) {}
  }

  let toastTimer = null;
  function showToast(msg, duration = 1800) {
    toastEl.textContent = msg;
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.hidden = true;
    }, duration);
  }

  // ==================== WEBSOCKET CLIENT ====================
  function wsProtocol() {
    return window.location.protocol === "https:" ? "wss:" : "ws:";
  }

  function sendJson(payload) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }

  function sendKey(code) {
    haptic(10);
    sendJson({ type: "key", code });
  }

  function sendHotkey(keys) {
    haptic(14);
    sendJson({ type: "hotkey", keys });
  }

  function sendText(value) {
    if (!value) return;
    sendJson({ type: "text", value });
  }

  // Native Android hooks
  window.sendRemoteKey = (code) => sendKey(code);
  window.onNativeVoiceResult = (spokenText) => handleDictatedText(spokenText);
  window.onNativeMicState = (state, detail) => applyMicUiState(state, detail);
  window.onNativeMicLevel = (level) => {
    const pct = Math.min(100, Math.max(0, Math.round(level * 100)));
    vuBarFill.style.width = `${pct}%`;
  };

  function connectWebSocket() {
    clearTimeout(reconnectTimer);
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return;
    }

    setConnectionStatus("connecting");
    const url = `${wsProtocol()}//${window.location.host}/ws`;
    ws = new WebSocket(url);

    ws.onopen = () => {
      setConnectionStatus("connected");
      const clientName = hasAndroidBridge()
        ? window.AndroidBridge.getClientName()
        : (navigator.userAgent.includes("Mobile") ? "Mobile Browser" : "Web Browser");

      sendJson({
        type: "hello",
        client_name: clientName,
        platform: hasAndroidBridge() ? "android" : "web",
      });

      clearInterval(pingTimer);
      pingTimer = setInterval(() => {
        sendJson({ type: "ping", ts: Date.now() });
      }, 4000);
      sendJson({ type: "ping", ts: Date.now() });
    };

    ws.onmessage = (event) => {
      try {
        handleServerMessage(JSON.parse(event.data));
      } catch (_) {}
    };

    ws.onclose = () => {
      clearInterval(pingTimer);
      setConnectionStatus("error");
      reconnectTimer = setTimeout(connectWebSocket, 1500);
    };

    ws.onerror = () => {
      setConnectionStatus("error");
    };
  }

  function handleServerMessage(msg) {
    switch (msg.type) {
      case "apps":
        renderApps(msg.items || []);
        break;
      case "host_info":
        hostInfo = msg;
        updateHostHeader();
        updatePcMicBadge();
        updateHttpsMicBanner();
        loadPcAudioDevices();
        break;
      case "pong":
        if (typeof msg.ts === "number") {
          lastRttMs = Math.max(1, Date.now() - msg.ts);
          updateHostHeader();
        }
        break;
      case "mic_status":
        if (msg.error) showToast(msg.error, 2800);
        hostInfo.mic_ready = !!msg.ready;
        if (msg.device) hostInfo.mic_device = msg.device;
        if (msg.device_index !== undefined) hostInfo.mic_device_index = msg.device_index;
        if (msg.paired_mic !== undefined) hostInfo.mic_paired_input = msg.paired_mic;
        if (msg.verified !== undefined) hostInfo.mic_verified = !!msg.verified;
        updatePcMicBadge();
        loadPcAudioDevices();
        break;
      case "launch_result":
        if (!msg.ok && msg.error) {
          showToast(`PC could not open link: ${msg.error}`, 3200);
        }
        break;
      default:
        break;
    }
  }

  function setConnectionStatus(state) {
    connDot.classList.remove("connected", "error");
    if (state === "connected") {
      connDot.classList.add("connected");
      offlineBanner.hidden = true;
    } else if (state === "error") {
      connDot.classList.add("error");
      offlineBanner.hidden = false;
      hostSubEl.textContent = "Reconnecting…";
    } else {
      hostSubEl.textContent = "Connecting…";
    }
  }

  btnReconnectNow.addEventListener("click", () => {
    haptic(12);
    connectWebSocket();
  });

  function updateHostHeader() {
    hostNameEl.textContent = hostInfo.name || window.location.hostname || "RemotePlus";
    const parts = [];
    if (hostInfo.os) parts.push(hostInfo.os);
    if (lastRttMs !== null) parts.push(`${lastRttMs}ms`);
    hostSubEl.textContent = parts.join(" · ") || "Wi-Fi";
  }

  function updatePcMicBadge() {
    if (hostInfo.mic_ready) {
      const devName = hostInfo.mic_device || "";
      const pairedMic = hostInfo.mic_paired_input || "";
      const shortName = (pairedMic || devName).length > 26
        ? `${(pairedMic || devName).slice(0, 25)}…`
        : (pairedMic || devName);

      if (hostInfo.mic_verified && pairedMic) {
        pcMicBadge.textContent = `✓ ${shortName}`;
        pcMicBadge.className = "badge ready";
        micHintNote.textContent =
          `Verified wireless mic active! Select "${pairedMic}" as your Microphone in Windows Sound Settings, Discord, Zoom, or Chrome.`;
      } else if (pairedMic) {
        pcMicBadge.textContent = `⚠ ${shortName}`;
        pcMicBadge.className = "badge warn";
        micHintNote.textContent =
          `Selected "${devName}" did not pass loopback check (driver may be uninstalled/inactive). Switch device above or run setup_virtual_mic.ps1 for dedicated VB-Cable.`;
      } else {
        pcMicBadge.textContent = shortName ? `PC: ${shortName}` : "Monitor";
        pcMicBadge.className = "badge ready";
        micHintNote.textContent =
          "Monitor mode: plays to PC speakers/headphones so you can hear your phone mic directly. Pick a [Verified Mic ✓] device above to feed apps as a real microphone.";
      }
    } else {
      pcMicBadge.textContent = "No Active Mic Driver";
      pcMicBadge.className = "badge warn";
      micHintNote.textContent =
        "No active virtual mic driver verified yet. Select a device above or run tv-box-host/setup_virtual_mic.ps1 on Windows to install the free VB-Audio Virtual Cable driver.";
    }
  }

  function getHttpsMicUrl() {
    if (hostInfo.https_url) return `${hostInfo.https_url}/#tvmic`;
    if (hostInfo.https_port) return `https://${window.location.hostname}:${hostInfo.https_port}/#tvmic`;
    return `https://${window.location.hostname}:8443/#tvmic`;
  }

  function updateHttpsMicBanner() {
    const needsHttps = !hasAndroidBridge() && !window.isSecureContext;
    httpsMicBanner.hidden = !needsHttps;
  }

  async function loadPcAudioDevices() {
    try {
      const resp = await fetch("/api/audio/devices");
      if (!resp.ok) return;
      const data = await resp.json();
      const list = Array.isArray(data.devices) ? data.devices : [];
      pcAudioDeviceSelect.innerHTML = "";
      if (!list.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No PC audio devices found";
        pcAudioDeviceSelect.appendChild(opt);
        return;
      }
      list.forEach((dev) => {
        const opt = document.createElement("option");
        opt.value = String(dev.index);
        let tag = " [Monitor]";
        if (dev.verified === true) tag = " [Verified Mic ✓]";
        else if (dev.verified === false && dev.is_virtual) tag = " [Inactive / Not Running]";
        else if (dev.is_virtual) tag = " [Virtual]";
        opt.textContent = `${dev.name}${tag}`;
        if (data.selected_index === dev.index) {
          opt.selected = true;
        }
        pcAudioDeviceSelect.appendChild(opt);
      });
    } catch (_) {}
  }

  pcAudioDeviceSelect.addEventListener("change", async () => {
    const val = pcAudioDeviceSelect.value;
    if (!val) return;
    haptic(10);
    try {
      const resp = await fetch("/api/audio/device", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ device: Number(val) }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(data.detail || "Could not switch PC audio device", 2800);
        return;
      }
      hostInfo.mic_ready = !!data.ready;
      hostInfo.mic_device = data.device || "";
      hostInfo.mic_device_index = data.device_index;
      hostInfo.mic_paired_input = data.paired_mic || "";
      hostInfo.mic_verified = !!data.verified;
      updatePcMicBadge();
      loadPcAudioDevices();
      showToast(data.verified ? `Verified Mic: ${data.paired_mic || data.device}` : `Switched -> ${data.device}`, 2600);
    } catch (_) {
      showToast("Network error switching audio device", 2400);
    }
  });

  btnVerifyPcMic.addEventListener("click", async () => {
    haptic(12);
    btnVerifyPcMic.disabled = true;
    try {
      const resp = await fetch("/api/audio/verify", { method: "POST" });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(data.detail || "Verify unavailable (restart main.py)", 2800);
        return;
      }
      hostInfo.mic_verified = !!data.verified;
      if (data.paired_mic !== undefined) hostInfo.mic_paired_input = data.paired_mic;
      updatePcMicBadge();
      loadPcAudioDevices();
      showToast(data.message || (data.verified ? "Mic verified!" : "No loopback signal"), 3800);
    } catch (_) {
      showToast("Could not reach PC to verify mic", 2600);
    } finally {
      btnVerifyPcMic.disabled = false;
    }
  });

  btnTestPcTone.addEventListener("click", async () => {
    haptic(12);
    try {
      const resp = await fetch("/api/audio/test-tone", { method: "POST" });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(data.detail || "Test tone failed", 2600);
        return;
      }
      showToast(data.message || "Played test tone to PC", 2200);
    } catch (_) {
      showToast("Could not trigger PC test tone", 2400);
    }
  });

  btnOpenHttps.addEventListener("click", () => {
    haptic(15);
    window.location.href = getHttpsMicUrl();
  });

  function normalizeClientUrl(raw) {
    const trimmed = String(raw || "").trim();
    if (!trimmed || /\s/.test(trimmed)) return null;
    const hasScheme = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed);
    const isHostPort = /^[a-zA-Z0-9.-]+:\d+(\/|$)/.test(trimmed);
    const candidate = (!hasScheme || isHostPort) ? `https://${trimmed}` : trimmed;
    try {
      const parsed = new URL(candidate);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
      return parsed.href;
    } catch (_) {
      return null;
    }
  }

  async function launchDynamicUrl(rawUrl, label = "") {
    const normalized = normalizeClientUrl(rawUrl);
    if (!normalized) {
      showToast("Enter a valid website link (e.g. youtube.com)", 2400);
      return false;
    }
    haptic(15);
    const shortLabel = label || normalized.replace(/^https?:\/\//, "").slice(0, 36);

    // Prefer HTTP POST /api/launch so we get immediate delivery confirmation even if WS is busy
    try {
      const resp = await fetch("/api/launch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: normalized }),
      });
      if (resp.ok) {
        showToast(`Opened ${shortLabel} on PC`);
        return true;
      }
      if (resp.status === 404 || resp.status === 405) {
        // Older host process without /api/launch -> fallback to WebSocket launch
        if (sendJson({ type: "launch", url: normalized })) {
          showToast(`Opening ${shortLabel} on PC`);
          return true;
        }
        showToast("Not connected to PC — make sure main.py is running", 3200);
        return false;
      }
      const err = await resp.json().catch(() => ({}));
      showToast(err.detail || "PC could not open link", 3000);
      return false;
    } catch (_) {
      // Network unreachable: try WS only if still open, otherwise tell user clearly
      if (sendJson({ type: "launch", url: normalized })) {
        showToast(`Opening ${shortLabel} on PC`);
        return true;
      }
      showToast("Cannot reach PC — check that main.py is running on your PC", 3400);
      return false;
    }
  }

  function loadLocalAppsFallback() {
    try {
      const raw = localStorage.getItem("rp_local_apps_override");
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : null;
    } catch (_) {
      return null;
    }
  }

  function renderApps(items, fromServer = true) {
    if (fromServer) {
      const localOverride = loadLocalAppsFallback();
      currentApps = localOverride || (Array.isArray(items) ? items : []);
    } else {
      currentApps = Array.isArray(items) ? items : [];
    }
    appLauncherBar.innerHTML = "";

    if (!currentApps.length) {
      const span = document.createElement("span");
      span.className = "empty-apps";
      span.textContent = "No quick launch apps yet — tap + Add to create one.";
      appLauncherBar.appendChild(span);
      return;
    }

    currentApps.forEach((item, index) => {
      const wrap = document.createElement("div");
      wrap.className = "app-tile-wrap" + (appsEditMode ? " editing" : "");

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "app-tile-btn";
      btn.textContent = item.name || item.url;
      btn.title = item.url || "";

      btn.addEventListener("click", () => {
        if (appsEditMode) {
          openAppEditor(index);
          return;
        }
        launchDynamicUrl(item.url, item.name);
      });

      // Long-press shortcut to edit any quick launch tile directly
      let holdTimer = null;
      btn.addEventListener("pointerdown", () => {
        if (appsEditMode) return;
        holdTimer = setTimeout(() => {
          holdTimer = null;
          haptic(18);
          openAppEditor(index);
        }, 520);
      });
      const clearHold = () => {
        if (holdTimer) {
          clearTimeout(holdTimer);
          holdTimer = null;
        }
      };
      btn.addEventListener("pointerup", clearHold);
      btn.addEventListener("pointercancel", clearHold);
      btn.addEventListener("pointerleave", clearHold);

      wrap.appendChild(btn);

      if (appsEditMode) {
        const editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "app-tile-tool";
        editBtn.textContent = "✎";
        editBtn.title = `Edit ${item.name}`;
        editBtn.addEventListener("click", () => openAppEditor(index));
        wrap.appendChild(editBtn);

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "app-tile-tool del";
        delBtn.textContent = "✕";
        delBtn.title = `Delete ${item.name}`;
        delBtn.addEventListener("click", () => deleteQuickLaunchApp(index));
        wrap.appendChild(delBtn);
      }

      appLauncherBar.appendChild(wrap);
    });
  }

  function openAppEditor(index = null) {
    imeOverlay.hidden = true;
    settingsPopover.hidden = true;
    btnQuickIme.classList.remove("active");
    btnSettingsToggle.classList.remove("active");

    editingAppIndex = index;
    if (index !== null && currentApps[index]) {
      appEditorTitle.textContent = "Edit Quick Launch App";
      appEditName.value = currentApps[index].name || "";
      appEditUrl.value = currentApps[index].url || "";
      btnAppDelete.hidden = false;
    } else {
      appEditorTitle.textContent = "Add Quick Launch App";
      appEditName.value = "";
      appEditUrl.value = "";
      btnAppDelete.hidden = true;
    }

    appEditorDrawer.hidden = false;
    setTimeout(() => appEditName.focus(), 40);
  }

  function closeAppEditor() {
    appEditorDrawer.hidden = true;
    editingAppIndex = null;
    appEditName.blur();
    appEditUrl.blur();
  }

  async function saveQuickLaunchApp(launchAfterSave = false) {
    const rawUrl = appEditUrl.value.trim();
    const normalizedUrl = normalizeClientUrl(rawUrl);
    if (!normalizedUrl) {
      showToast("Enter a valid link URL (e.g. youtube.com)", 2400);
      appEditUrl.focus();
      return;
    }

    let name = appEditName.value.trim();
    if (!name) {
      try {
        name = new URL(normalizedUrl).hostname.replace(/^www\./, "");
      } catch (_) {
        name = "Website";
      }
    }

    const isEditing = editingAppIndex !== null;
    const endpoint = isEditing ? `/api/apps/${editingAppIndex}` : "/api/apps";
    const method = isEditing ? "PUT" : "POST";

    try {
      btnAppSave.disabled = true;
      btnAppSaveAndGo.disabled = true;
      const resp = await fetch(endpoint, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, url: normalizedUrl }),
      });
      const data = await resp.json().catch(() => ({}));

      if (resp.ok) {
        localStorage.removeItem("rp_local_apps_override");
        if (Array.isArray(data.items)) {
          renderApps(data.items, false);
        }
        haptic(15);
        closeAppEditor();
        if (launchAfterSave) {
          launchDynamicUrl(normalizedUrl, name);
        } else {
          showToast(isEditing ? `Saved ${name}` : `Added ${name}`);
        }
        return;
      }

      // If an older PC server process is still running (404/405), save locally & still allow immediate launch!
      if (resp.status === 404 || resp.status === 405) {
        const next = currentApps.slice();
        if (isEditing && editingAppIndex < next.length) {
          next[editingAppIndex] = { name, url: normalizedUrl };
        } else {
          next.push({ name, url: normalizedUrl });
        }
        localStorage.setItem("rp_local_apps_override", JSON.stringify(next));
        renderApps(next, false);
        haptic(15);
        closeAppEditor();
        if (launchAfterSave) {
          await launchDynamicUrl(normalizedUrl, name);
        } else {
          showToast(`Saved ${name} locally (restart main.py to persist to apps.json)`, 3400);
        }
        return;
      }

      showToast(data.detail || `Save failed (HTTP ${resp.status})`, 3000);
    } catch (_) {
      // Even if offline, save locally so user doesn't lose what they typed, and explain clearly
      const next = currentApps.slice();
      if (isEditing && editingAppIndex < next.length) {
        next[editingAppIndex] = { name, url: normalizedUrl };
      } else {
        next.push({ name, url: normalizedUrl });
      }
      localStorage.setItem("rp_local_apps_override", JSON.stringify(next));
      renderApps(next, false);
      closeAppEditor();
      showToast("Cannot reach PC host (saved locally) — check main.py is running", 3600);
    } finally {
      btnAppSave.disabled = false;
      btnAppSaveAndGo.disabled = false;
    }
  }

  async function deleteQuickLaunchApp(index) {
    const targetName = currentApps[index]?.name || "App";
    try {
      const resp = await fetch(`/api/apps/${index}`, { method: "DELETE" });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok) {
        localStorage.removeItem("rp_local_apps_override");
        if (Array.isArray(data.items)) {
          renderApps(data.items, false);
        }
        haptic(15);
        closeAppEditor();
        showToast(`Removed ${targetName}`);
        return;
      }
      if (resp.status === 404 || resp.status === 405) {
        const next = currentApps.filter((_, i) => i !== index);
        localStorage.setItem("rp_local_apps_override", JSON.stringify(next));
        renderApps(next, false);
        haptic(15);
        closeAppEditor();
        showToast(`Removed ${targetName} locally (restart main.py to persist)`, 3000);
        return;
      }
      showToast(data.detail || `Delete failed (HTTP ${resp.status})`, 2600);
    } catch (_) {
      showToast("Cannot reach PC host — check main.py is running", 3000);
    }
  }

  btnQuickUrlGo.addEventListener("click", async () => {
    if (await launchDynamicUrl(quickUrlInput.value)) {
      quickUrlInput.value = "";
      quickUrlInput.blur();
    }
  });
  quickUrlInput.addEventListener("keydown", async (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      if (await launchDynamicUrl(quickUrlInput.value)) {
        quickUrlInput.value = "";
        quickUrlInput.blur();
      }
    }
  });

  btnAddApp.addEventListener("click", () => {
    haptic(10);
    openAppEditor(null);
  });

  btnEditApps.addEventListener("click", () => {
    haptic(10);
    appsEditMode = !appsEditMode;
    btnEditApps.classList.toggle("active", appsEditMode);
    btnEditApps.textContent = appsEditMode ? "Done" : "Edit";
    renderApps(currentApps, false);
  });

  btnAppSave.addEventListener("click", () => saveQuickLaunchApp(false));
  btnAppSaveAndGo.addEventListener("click", () => saveQuickLaunchApp(true));
  btnAppCancel.addEventListener("click", closeAppEditor);
  btnAppEditorClose.addEventListener("click", closeAppEditor);
  btnAppDelete.addEventListener("click", () => {
    if (editingAppIndex !== null) deleteQuickLaunchApp(editingAppIndex);
  });
  appEditUrl.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      saveQuickLaunchApp(true);
    }
  });

  // ==================== LANDSCAPE HARDWARE KEYBOARD EMULATOR ====================
  // 5-row compact ANSI layout with 3 layers (Base QWERTY, Fn/F1-F12/Shortcuts, Sym)
  // Supports:
  //  - Sticky one-shot modifiers (tap Shift/Ctrl/Alt/Win -> auto-releases after next key)
  //  - Double-tap modifier to LOCK (teal glow) + real Caps Lock
  //  - Multi-touch thumb chording (hold Shift/Ctrl with left thumb, tap keys with right thumb!)
  //  - Hold-to-repeat on Backspace, Delete, Space, and Arrow keys
  const kbd = {
    layer: "base", // "base" | "fn" | "sym"
    capsLock: false,
    // modifier state: 0 = off, 1 = one-shot, 2 = locked
    mods: { shift: 0, ctrl: 0, alt: 0, win: 0 },
    heldMods: new Set(),
    lastModTapTime: { shift: 0, ctrl: 0, alt: 0, win: 0 },
    modUsedWhileHeld: { shift: false, ctrl: false, alt: false, win: false },
  };

  const LAYER_BASE = [
    [
      { label: "Esc", code: "ESCAPE", w: 1.15, mod: true },
      { ch: "1", shift: "!" }, { ch: "2", shift: "@" }, { ch: "3", shift: "#" },
      { ch: "4", shift: "$" }, { ch: "5", shift: "%" }, { ch: "6", shift: "^" },
      { ch: "7", shift: "&" }, { ch: "8", shift: "*" }, { ch: "9", shift: "(" },
      { ch: "0", shift: ")" },
      { label: "⌫", code: "BACKSPACE", w: 1.45, mod: true, repeat: true },
    ],
    [
      { label: "Tab", code: "TAB", w: 1.3, mod: true },
      { ch: "q" }, { ch: "w" }, { ch: "e" }, { ch: "r" }, { ch: "t" },
      { ch: "y" }, { ch: "u" }, { ch: "i" }, { ch: "o" }, { ch: "p" },
      { label: "Del", code: "DELETE", w: 1.2, mod: true, repeat: true },
    ],
    [
      { label: "Caps", action: "caps", w: 1.45, mod: true },
      { ch: "a" }, { ch: "s" }, { ch: "d" }, { ch: "f" }, { ch: "g" },
      { ch: "h" }, { ch: "j" }, { ch: "k" }, { ch: "l" },
      { ch: ";", shift: ":" },
      { label: "Enter ↵", code: "ENTER", w: 1.7, accent: true },
    ],
    [
      { label: "⇧ Shift", modifier: "shift", w: 1.75, mod: true },
      { ch: "z" }, { ch: "x" }, { ch: "c" }, { ch: "v" }, { ch: "b" },
      { ch: "n" }, { ch: "m" },
      { ch: ",", shift: "<" }, { ch: ".", shift: ">" }, { ch: "/", shift: "?" },
      { label: "↑", code: "UP", w: 1.1, mod: true, repeat: true },
    ],
    [
      { label: "Ctrl", modifier: "ctrl", w: 1.25, mod: true },
      { label: "Win", modifier: "win", w: 1.1, mod: true },
      { label: "Alt", modifier: "alt", w: 1.1, mod: true },
      { label: "Sym", layerToggle: "sym", w: 1.15, mod: true },
      { label: "Space", code: "SPACE", w: 3.35, space: true, repeat: true },
      { label: "Fn", layerToggle: "fn", w: 1.1, mod: true },
      { label: "←", code: "LEFT", w: 1.05, mod: true, repeat: true },
      { label: "↓", code: "DOWN", w: 1.05, mod: true, repeat: true },
      { label: "→", code: "RIGHT", w: 1.05, mod: true, repeat: true },
    ],
  ];

  const LAYER_FN = [
    [
      { label: "Esc", code: "ESCAPE", w: 1.15, mod: true },
      { label: "F1", code: "F1" }, { label: "F2", code: "F2" }, { label: "F3", code: "F3" },
      { label: "F4", code: "F4" }, { label: "F5", code: "F5" }, { label: "F6", code: "F6" },
      { label: "F7", code: "F7" }, { label: "F8", code: "F8" }, { label: "F9", code: "F9" },
      { label: "F10", code: "F10" },
      { label: "⌫", code: "BACKSPACE", w: 1.45, mod: true, repeat: true },
    ],
    [
      { label: "F11", code: "F11", w: 1.15 }, { label: "F12", code: "F12", w: 1.15 },
      { label: "Home", code: "HOME" }, { label: "End", code: "END" },
      { label: "PgUp", code: "PAGE_UP" }, { label: "PgDn", code: "PAGE_DOWN" },
      { label: "Ins", code: "INSERT" }, { label: "PrtSc", code: "PRINT_SCREEN" },
      { label: "Vol−", code: "VOLUME_DOWN" }, { label: "Mute", code: "MUTE" },
      { label: "Vol+", code: "VOLUME_UP" },
      { label: "Del", code: "DELETE", w: 1.2, mod: true, repeat: true },
    ],
    [
      { label: "All", hotkey: ["ctrl", "a"], w: 1.2 },
      { label: "Copy", hotkey: ["ctrl", "c"], w: 1.2 },
      { label: "Paste", hotkey: ["ctrl", "v"], w: 1.2 },
      { label: "Cut", hotkey: ["ctrl", "x"], w: 1.15 },
      { label: "Undo", hotkey: ["ctrl", "z"], w: 1.2 },
      { label: "Redo", hotkey: ["ctrl", "y"], w: 1.2 },
      { label: "Save", hotkey: ["ctrl", "s"], w: 1.15 },
      { label: "Find", hotkey: ["ctrl", "f"], w: 1.15 },
      { label: "NewTab", hotkey: ["ctrl", "t"], w: 1.3 },
      { label: "Close", hotkey: ["ctrl", "w"], w: 1.2 },
      { label: "AltTab", hotkey: ["alt", "tab"], w: 1.35, accent: true },
    ],
    [
      { label: "⇧ Shift", modifier: "shift", w: 1.6, mod: true },
      { label: "Alt+F4", hotkey: ["alt", "f4"], w: 1.35 },
      { label: "Desk", hotkey: ["win", "d"], w: 1.2 },
      { label: "TaskMgr", hotkey: ["ctrl", "shift", "escape"], w: 1.5 },
      { label: "⏮", code: "MEDIA_PREV", w: 1.05 },
      { label: "⏯", code: "MEDIA_PLAY_PAUSE", w: 1.1 },
      { label: "⏭", code: "MEDIA_NEXT", w: 1.05 },
      { ch: "`", shift: "~" }, { ch: "-", shift: "_" }, { ch: "=", shift: "+" },
      { label: "↑", code: "UP", w: 1.1, mod: true, repeat: true },
    ],
    LAYER_BASE[4],
  ];

  const LAYER_SYM = [
    [
      { label: "Esc", code: "ESCAPE", w: 1.15, mod: true },
      { ch: "!" }, { ch: "@" }, { ch: "#" }, { ch: "$" }, { ch: "%" },
      { ch: "^" }, { ch: "&" }, { ch: "*" }, { ch: "(" }, { ch: ")" },
      { label: "⌫", code: "BACKSPACE", w: 1.45, mod: true, repeat: true },
    ],
    [
      { label: "Tab", code: "TAB", w: 1.3, mod: true },
      { ch: "`" }, { ch: "~" }, { ch: "-" }, { ch: "_" }, { ch: "=" },
      { ch: "+" }, { ch: "[" }, { ch: "]" }, { ch: "{" }, { ch: "}" },
      { label: "Del", code: "DELETE", w: 1.2, mod: true, repeat: true },
    ],
    [
      { label: "ABC", layerToggle: "base", w: 1.45, mod: true },
      { ch: "\\" }, { ch: "|" }, { ch: ";" }, { ch: ":" }, { ch: "'" },
      { ch: '"' }, { ch: "," }, { ch: "." }, { ch: "/" }, { ch: "?" },
      { label: "Enter ↵", code: "ENTER", w: 1.7, accent: true },
    ],
    [
      { label: "⇧ Shift", modifier: "shift", w: 1.75, mod: true },
      { ch: "<" }, { ch: ">" }, { ch: "7" }, { ch: "8" }, { ch: "9" },
      { ch: "4" }, { ch: "5" }, { ch: "6" }, { ch: "1" }, { ch: "2" },
      { label: "↑", code: "UP", w: 1.1, mod: true, repeat: true },
    ],
    LAYER_BASE[4],
  ];

  function isShiftEngaged() {
    return kbd.mods.shift > 0 || kbd.heldMods.has("shift");
  }

  function getActiveModifiersList() {
    const list = [];
    for (const m of ["ctrl", "alt", "win", "shift"]) {
      if (kbd.mods[m] > 0 || kbd.heldMods.has(m)) {
        list.push(m);
      }
    }
    return list;
  }

  function clearOneShotModifiers() {
    let changed = false;
    for (const m of ["ctrl", "alt", "win", "shift"]) {
      if (kbd.mods[m] === 1 && !kbd.heldMods.has(m)) {
        kbd.mods[m] = 0;
        changed = true;
      }
      if (kbd.heldMods.has(m)) {
        kbd.modUsedWhileHeld[m] = true;
      }
    }
    if (changed) renderKeyboard();
  }

  function dispatchVirtualKey(def) {
    // 1. Direct preset shortcut button (e.g. Copy / Alt+Tab)
    if (def.hotkey) {
      sendHotkey(def.hotkey);
      return;
    }

    const activeMods = getActiveModifiersList();
    const hasComboMod = activeMods.some((m) => m !== "shift");
    const shiftOn = isShiftEngaged();

    // 2. Character key (letters, digits, punctuation)
    if (def.ch) {
      haptic(9);
      if (hasComboMod) {
        // Send real OS hotkey combo (e.g. Ctrl+C, Ctrl+Shift+T, Win+R)
        sendHotkey([...activeMods, def.ch.toLowerCase()]);
      } else {
        let outChar = def.ch;
        if (/^[a-z]$/.test(def.ch)) {
          const upper = shiftOn !== kbd.capsLock; // XOR Shift with CapsLock just like a real PC
          outChar = upper ? def.ch.toUpperCase() : def.ch;
        } else if (shiftOn && def.shift) {
          outChar = def.shift;
        }
        sendText(outChar);
      }
      clearOneShotModifiers();
      return;
    }

    // 3. Special / named hardware key (Enter, Tab, Arrows, F1-F12, Backspace, etc.)
    if (def.code) {
      if (activeMods.length > 0) {
        sendHotkey([...activeMods, def.code]);
        clearOneShotModifiers();
      } else {
        sendKey(def.code);
      }
    }
  }

  function renderKeyboard() {
    const rows =
      kbd.layer === "fn" ? LAYER_FN : kbd.layer === "sym" ? LAYER_SYM : LAYER_BASE;
    const shiftOn = isShiftEngaged();

    keyboardGrid.innerHTML = "";

    rows.forEach((row) => {
      const rowEl = document.createElement("div");
      rowEl.className = "kbd-row";

      row.forEach((def) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "ekey";
        if (def.mod) btn.classList.add("mod");
        if (def.accent) btn.classList.add("accent");
        if (def.space) btn.classList.add("space");
        if (def.w) btn.style.setProperty("--w", String(def.w));

        // Visual active states for modifiers / caps / layers
        if (def.modifier) {
          const st = kbd.mods[def.modifier];
          if (st === 2) btn.classList.add("active-locked");
          else if (st === 1 || kbd.heldMods.has(def.modifier)) btn.classList.add("active-once");
        }
        if (def.action === "caps" && kbd.capsLock) {
          btn.classList.add("active-locked");
        }
        if (def.layerToggle && kbd.layer === def.layerToggle && def.layerToggle !== "base") {
          btn.classList.add("active-locked");
        }

        // Keycap legend rendering
        let mainText = def.label || "";
        let subText = "";
        if (def.ch) {
          if (/^[a-z]$/.test(def.ch)) {
            mainText = (shiftOn !== kbd.capsLock) ? def.ch.toUpperCase() : def.ch;
          } else if (def.shift) {
            mainText = shiftOn ? def.shift : def.ch;
            subText = shiftOn ? def.ch : def.shift;
          } else {
            mainText = def.ch;
          }
        }

        if (subText) {
          const subSpan = document.createElement("span");
          subSpan.className = "k-sub";
          subSpan.textContent = subText;
          btn.appendChild(subSpan);
        }
        const mainSpan = document.createElement("span");
        mainSpan.className = "k-main";
        mainSpan.textContent = mainText;
        btn.appendChild(mainSpan);

        // Bind instant low-latency pointer events (multi-touch + hold-to-repeat!)
        let repeatDelay = null;
        let repeatInterval = null;

        const stopRepeat = () => {
          clearTimeout(repeatDelay);
          clearInterval(repeatInterval);
          repeatDelay = null;
          repeatInterval = null;
          btn.classList.remove("pressed");
        };

        btn.addEventListener("pointerdown", (e) => {
          e.preventDefault();
          btn.classList.add("pressed");

          // Layer switch key
          if (def.layerToggle) {
            haptic(12);
            if (def.layerToggle === "base") {
              kbd.layer = "base";
            } else {
              kbd.layer = kbd.layer === def.layerToggle ? "base" : def.layerToggle;
            }
            renderKeyboard();
            return;
          }

          // Caps Lock key (updates local display AND toggles PC state smoothly)
          if (def.action === "caps") {
            haptic(12);
            kbd.capsLock = !kbd.capsLock;
            renderKeyboard();
            return;
          }

          // Holdable / Sticky / Double-Tap-Lock Modifier key
          if (def.modifier) {
            const m = def.modifier;
            haptic(10);
            kbd.heldMods.add(m);
            kbd.modUsedWhileHeld[m] = false;
            btn.classList.add("active-once");
            return;
          }

          // Normal / Special / Hotkey press
          dispatchVirtualKey(def);

          if (def.repeat) {
            repeatDelay = setTimeout(() => {
              repeatInterval = setInterval(() => dispatchVirtualKey(def), 62);
            }, 340);
          }
        });

        btn.addEventListener("pointerup", (e) => {
          e.preventDefault();
          stopRepeat();

          if (def.modifier) {
            const m = def.modifier;
            kbd.heldMods.delete(m);
            if (!kbd.modUsedWhileHeld[m]) {
              const now = Date.now();
              if (kbd.mods[m] === 1 && now - kbd.lastModTapTime[m] < 360) {
                // Double-tap -> Lock modifier
                kbd.mods[m] = 2;
              } else if (kbd.mods[m] > 0) {
                kbd.mods[m] = 0;
              } else {
                kbd.mods[m] = 1;
              }
              kbd.lastModTapTime[m] = now;
            }
            renderKeyboard();
          }
        });

        btn.addEventListener("pointercancel", () => {
          stopRepeat();
          if (def.modifier) {
            kbd.heldMods.delete(def.modifier);
            renderKeyboard();
          }
        });

        btn.addEventListener("pointerleave", () => {
          if (repeatDelay || repeatInterval) stopRepeat();
        });

        rowEl.appendChild(btn);
      });

      keyboardGrid.appendChild(rowEl);
    });
  }

  // ==================== TOUCHPAD GESTURE ENGINE ====================
  const pad = {
    maxFingers: 0,
    startTime: 0,
    totalDist: 0,
    lastSingle: null,
    lastTwoCenter: null,
    lastTapEndTime: 0,
    isDragLocked: false,
    pendingMoveX: 0,
    pendingMoveY: 0,
    pendingScrollX: 0,
    pendingScrollY: 0,
    rafScheduled: false,
  };

  function flushMotionFrame() {
    pad.rafScheduled = false;
    if (Math.abs(pad.pendingMoveX) > 0.01 || Math.abs(pad.pendingMoveY) > 0.01) {
      sendJson({
        type: "move",
        dx: Number(pad.pendingMoveX.toFixed(2)),
        dy: Number(pad.pendingMoveY.toFixed(2)),
      });
      pad.pendingMoveX = 0;
      pad.pendingMoveY = 0;
    }
    if (Math.abs(pad.pendingScrollX) > 0.01 || Math.abs(pad.pendingScrollY) > 0.01) {
      sendJson({
        type: "scroll",
        dx: Number(pad.pendingScrollX.toFixed(2)),
        dy: Number(pad.pendingScrollY.toFixed(2)),
      });
      pad.pendingScrollX = 0;
      pad.pendingScrollY = 0;
    }
  }

  function scheduleMotionFlush() {
    if (!pad.rafScheduled) {
      pad.rafScheduled = true;
      requestAnimationFrame(flushMotionFrame);
    }
  }

  function updateGlow(clientX, clientY, visible) {
    if (!visible) {
      touchGlow.classList.remove("visible");
      return;
    }
    const rect = touchpad.getBoundingClientRect();
    touchGlow.style.left = `${clientX - rect.left}px`;
    touchGlow.style.top = `${clientY - rect.top}px`;
    touchGlow.classList.add("visible");
  }

  function getTwoFingerCenter(touches) {
    const t0 = touches[0];
    const t1 = touches[1];
    return { x: (t0.clientX + t1.clientX) / 2, y: (t0.clientY + t1.clientY) / 2 };
  }

  // Use targetTouches on the touchpad so left-thumb keyboard taps NEVER interfere with right-thumb trackpad moves!
  touchpad.addEventListener(
    "touchstart",
    (e) => {
      e.preventDefault();
      const touches = e.targetTouches;
      const now = Date.now();
      touchpad.classList.add("active-touch");

      if (touches.length === 1 && pad.maxFingers === 0) {
        pad.startTime = now;
        pad.totalDist = 0;
        pad.maxFingers = 1;
        pad.lastSingle = { x: touches[0].clientX, y: touches[0].clientY };
        updateGlow(touches[0].clientX, touches[0].clientY, true);

        if (now - pad.lastTapEndTime < 260) {
          pad.isDragLocked = true;
          touchpad.classList.add("dragging");
          dragBadge.hidden = false;
          haptic(18);
          sendJson({ type: "mouse_down", button: "left" });
        }
      } else if (touches.length >= 2) {
        if (pad.isDragLocked) {
          pad.isDragLocked = false;
          touchpad.classList.remove("dragging");
          dragBadge.hidden = true;
          sendJson({ type: "mouse_up", button: "left" });
        }
        pad.maxFingers = Math.max(pad.maxFingers, touches.length);
        pad.lastTwoCenter = getTwoFingerCenter(touches);
        updateGlow(pad.lastTwoCenter.x, pad.lastTwoCenter.y, true);
      }
    },
    { passive: false }
  );

  touchpad.addEventListener(
    "touchmove",
    (e) => {
      e.preventDefault();
      const touches = e.targetTouches;
      if (touches.length === 1 && pad.maxFingers === 1 && pad.lastSingle) {
        const cur = { x: touches[0].clientX, y: touches[0].clientY };
        const rawDx = cur.x - pad.lastSingle.x;
        const rawDy = cur.y - pad.lastSingle.y;
        pad.lastSingle = cur;

        const dist = Math.hypot(rawDx, rawDy);
        pad.totalDist += dist;

        const accel = 1 + Math.min(dist, 24) * 0.032;
        pad.pendingMoveX += rawDx * prefs.sensitivity * accel;
        pad.pendingMoveY += rawDy * prefs.sensitivity * accel;
        scheduleMotionFlush();
        updateGlow(cur.x, cur.y, true);
      } else if (touches.length >= 2) {
        const center = getTwoFingerCenter(touches);
        if (pad.lastTwoCenter) {
          const dx = center.x - pad.lastTwoCenter.x;
          const dy = center.y - pad.lastTwoCenter.y;
          pad.totalDist += Math.hypot(dx, dy);

          const dir = prefs.naturalScroll ? 1 : -1;
          pad.pendingScrollX += (dx / 18) * prefs.scrollSpeed * dir;
          pad.pendingScrollY += (dy / 14) * prefs.scrollSpeed * dir;
          scheduleMotionFlush();
        }
        pad.lastTwoCenter = center;
        updateGlow(center.x, center.y, true);
      }
    },
    { passive: false }
  );

  function handleTouchFinish(e) {
    e.preventDefault();
    const touches = e.targetTouches;
    const now = Date.now();
    const elapsed = now - pad.startTime;

    if (touches.length === 0) {
      touchpad.classList.remove("active-touch");
      updateGlow(0, 0, false);

      if (pad.isDragLocked) {
        pad.isDragLocked = false;
        touchpad.classList.remove("dragging");
        dragBadge.hidden = true;
        sendJson({ type: "mouse_up", button: "left" });
        if (pad.totalDist < 8 && elapsed < 220) pad.lastTapEndTime = 0;
      } else if (pad.totalDist < 12 && elapsed < 280) {
        if (pad.maxFingers === 1) {
          haptic(10);
          sendJson({ type: "click", button: "left" });
          pad.lastTapEndTime = now;
        } else if (pad.maxFingers === 2) {
          haptic(18);
          sendJson({ type: "click", button: "right" });
          pad.lastTapEndTime = 0;
        }
      } else {
        pad.lastTapEndTime = 0;
      }

      pad.maxFingers = 0;
      pad.lastSingle = null;
      pad.lastTwoCenter = null;
    } else if (touches.length === 1) {
      pad.lastSingle = { x: touches[0].clientX, y: touches[0].clientY };
      pad.lastTwoCenter = null;
    }
  }

  touchpad.addEventListener("touchend", handleTouchFinish, { passive: false });
  touchpad.addEventListener("touchcancel", handleTouchFinish, { passive: false });

  // Desktop mouse testing fallback
  let desktopMouseDown = false;
  let desktopLast = null;
  touchpad.addEventListener("mousedown", (e) => {
    desktopMouseDown = true;
    desktopLast = { x: e.clientX, y: e.clientY };
    touchpad.classList.add("active-touch");
  });
  window.addEventListener("mousemove", (e) => {
    if (!desktopMouseDown || !desktopLast) return;
    pad.pendingMoveX += (e.clientX - desktopLast.x) * prefs.sensitivity;
    pad.pendingMoveY += (e.clientY - desktopLast.y) * prefs.sensitivity;
    desktopLast = { x: e.clientX, y: e.clientY };
    scheduleMotionFlush();
  });
  window.addEventListener("mouseup", () => {
    desktopMouseDown = false;
    desktopLast = null;
    touchpad.classList.remove("active-touch");
  });

  // Soft mouse buttons (Left supports hold-to-drag)
  const btnLeftClick = $("btnLeftClick");
  let leftHeld = false;
  let leftHoldTimer = null;

  btnLeftClick.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    haptic(10);
    leftHeld = false;
    leftHoldTimer = setTimeout(() => {
      leftHeld = true;
      btnLeftClick.classList.add("held");
      sendJson({ type: "mouse_down", button: "left" });
    }, 240);
  });

  btnLeftClick.addEventListener("pointerup", () => {
    clearTimeout(leftHoldTimer);
    if (leftHeld) {
      leftHeld = false;
      btnLeftClick.classList.remove("held");
      sendJson({ type: "mouse_up", button: "left" });
    } else {
      sendJson({ type: "click", button: "left" });
    }
  });

  btnLeftClick.addEventListener("pointercancel", () => {
    clearTimeout(leftHoldTimer);
    if (leftHeld) {
      leftHeld = false;
      btnLeftClick.classList.remove("held");
      sendJson({ type: "mouse_up", button: "left" });
    }
  });

  $("btnMidClick").addEventListener("click", () => {
    haptic(12);
    sendJson({ type: "click", button: "middle" });
  });

  $("btnRightClick").addEventListener("click", () => {
    haptic(15);
    sendJson({ type: "click", button: "right" });
  });

  // ==================== PHONE SOFT-KEYBOARD / COMPOSE OVERLAY ====================
  const SENTINEL = "\u200B";
  imeLiveInput.value = SENTINEL;

  imeLiveInput.addEventListener("focus", () => {
    if (!imeLiveInput.value.startsWith(SENTINEL)) imeLiveInput.value = SENTINEL;
    requestAnimationFrame(() => {
      imeLiveInput.setSelectionRange(imeLiveInput.value.length, imeLiveInput.value.length);
    });
  });

  imeLiveInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      sendKey("ENTER");
      imeLiveInput.value = SENTINEL;
    } else if (e.key === "Backspace" && imeLiveInput.value === SENTINEL) {
      e.preventDefault();
      sendKey("BACKSPACE");
    }
  });

  imeLiveInput.addEventListener("input", () => {
    const val = imeLiveInput.value;
    if (val.length === 0) {
      sendKey("BACKSPACE");
    } else {
      const typed = val.replace(/\u200B/g, "");
      if (typed.length > 0) sendText(typed);
    }
    imeLiveInput.value = SENTINEL;
  });

  function sendComposeText() {
    const val = imeComposeInput.value;
    if (!val) return;
    haptic(12);
    sendText(val);
    imeComposeInput.value = "";
    showToast("Sent text");
  }

  $("btnImeSend").addEventListener("click", sendComposeText);
  imeComposeInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      sendComposeText();
    }
  });
  $("btnImeBksp").addEventListener("click", () => sendKey("BACKSPACE"));
  $("btnImeEnter").addEventListener("click", () => sendKey("ENTER"));

  btnImeModeLive.addEventListener("click", () => {
    btnImeModeLive.classList.add("active");
    btnImeModeCompose.classList.remove("active");
    imeLiveRow.hidden = false;
    imeComposeRow.hidden = true;
    imeLiveInput.focus();
  });

  btnImeModeCompose.addEventListener("click", () => {
    btnImeModeCompose.classList.add("active");
    btnImeModeLive.classList.remove("active");
    imeComposeRow.hidden = false;
    imeLiveRow.hidden = true;
    imeComposeInput.focus();
  });

  btnQuickIme.addEventListener("click", () => {
    settingsPopover.hidden = true;
    appEditorDrawer.hidden = true;
    btnSettingsToggle.classList.remove("active");
    const open = imeOverlay.hidden;
    imeOverlay.hidden = !open;
    btnQuickIme.classList.toggle("active", open);
    if (open) {
      (imeLiveRow.hidden ? imeComposeInput : imeLiveInput).focus();
    }
  });

  $("btnImeClose").addEventListener("click", () => {
    imeOverlay.hidden = true;
    btnQuickIme.classList.remove("active");
    imeLiveInput.blur();
    imeComposeInput.blur();
  });

  // ==================== VOICE-TO-TEXT DICTATION ====================
  function startVoiceDictation() {
    haptic(15);
    if (hasAndroidBridge() && typeof window.AndroidBridge.startVoiceInput === "function") {
      window.AndroidBridge.startVoiceInput();
      return;
    }

    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      showToast("Voice dictation requires the Android app or Chrome Speech API", 2800);
      return;
    }
    try {
      const rec = new SpeechRec();
      rec.lang = navigator.language || "en-US";
      rec.interimResults = false;
      showToast("Listening…", 3500);
      rec.onresult = (event) => {
        const transcript = event.results?.[0]?.[0]?.transcript?.trim();
        if (transcript) handleDictatedText(transcript);
      };
      rec.onerror = (err) => {
        showToast(`Speech error: ${err.error || "blocked over HTTP"}`, 2800);
      };
      rec.start();
    } catch (_) {
      showToast("Use the RemotePlus Android app for LAN voice dictation", 2800);
    }
  }

  function handleDictatedText(spokenText) {
    if (!spokenText) return;
    lastDictatedPhrase = spokenText;
    lastDictationText.textContent = `"${spokenText}"`;
    lastDictationBox.hidden = false;

    sendText(spokenText);
    if (prefs.autoEnterDictation) {
      setTimeout(() => sendKey("ENTER"), 60);
    }
    showToast(`Typed: ${spokenText.slice(0, 34)}`);
  }

  btnQuickDictate.addEventListener("click", startVoiceDictation);
  $("btnDictateBig").addEventListener("click", startVoiceDictation);
  $("btnResendDictation").addEventListener("click", () => {
    if (lastDictatedPhrase) handleDictatedText(lastDictatedPhrase);
  });

  // ==================== LIVE VIRTUAL MICROPHONE ====================
  function applyMicUiState(state, detail) {
    liveMicState = state;
    btnLiveMicToggle.classList.remove("live", "muted");
    btnHeaderMic.classList.remove("live", "muted");

    if (state === "streaming") {
      btnLiveMicToggle.classList.add("live");
      btnHeaderMic.classList.add("live");
      micOrbLabel.textContent = "LIVE · Stop";
      headerMicLabel.textContent = "LIVE";
      btnLiveMicMute.disabled = false;
      btnLiveMicMute.textContent = "Mute";
      liveMicMuted = false;
    } else if (state === "muted") {
      btnLiveMicToggle.classList.add("muted");
      btnHeaderMic.classList.add("muted");
      micOrbLabel.textContent = "MUTED";
      headerMicLabel.textContent = "Muted";
      btnLiveMicMute.disabled = false;
      btnLiveMicMute.textContent = "Unmute";
      liveMicMuted = true;
      vuBarFill.style.width = "0%";
    } else if (state === "connecting") {
      micOrbLabel.textContent = "Connecting…";
      headerMicLabel.textContent = "…";
      btnLiveMicMute.disabled = true;
    } else {
      micOrbLabel.textContent = "Go Live";
      headerMicLabel.textContent = "Mic";
      btnLiveMicMute.disabled = true;
      btnLiveMicMute.textContent = "Mute";
      liveMicMuted = false;
      vuBarFill.style.width = "0%";
    }

    if (detail) liveMicStatus.textContent = detail;
  }

  function toggleLiveMic() {
    haptic(18);
    if (liveMicState === "streaming" || liveMicState === "muted" || liveMicState === "connecting") {
      stopLiveMic();
    } else {
      startLiveMic();
    }
  }

  function startLiveMic() {
    if (hasAndroidBridge() && typeof window.AndroidBridge.startLiveMic === "function") {
      window.AndroidBridge.setLiveMicGain(prefs.micGain);
      window.AndroidBridge.startLiveMic(48000);
      applyMicUiState("connecting", "Starting Android virtual mic…");
      return;
    }
    startBrowserLiveMic();
  }

  function stopLiveMic() {
    if (hasAndroidBridge() && typeof window.AndroidBridge.stopLiveMic === "function") {
      window.AndroidBridge.stopLiveMic();
    }
    stopBrowserLiveMic();
    applyMicUiState("idle", "Off · 48 kHz PCM over Wi-Fi");
  }

  async function startBrowserLiveMic() {
    if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      updateHttpsMicBanner();
      setDeckMode("tvmic");
      const targetUrl = getHttpsMicUrl();
      applyMicUiState("error", "Browser requires HTTPS for phone mic — tap 'Switch to HTTPS' above.");
      showToast("Switching to HTTPS unlocks your phone microphone!", 3400);
      if (hostInfo.https_port) {
        // Keep the banner visible so user can tap immediately (and allow 1-click jump)
        btnOpenHttps.textContent = `🔒 Open HTTPS :${hostInfo.https_port}`;
      }
      void targetUrl;
      return;
    }

    try {
      applyMicUiState("connecting", "Opening phone microphone…");

      // Create & resume AudioContext synchronously inside user tap gesture (required on Chrome Android & iOS Safari)
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      try {
        webAudioCtx = new AudioCtx({ sampleRate: 48000 });
      } catch (_) {
        webAudioCtx = new AudioCtx();
      }
      if (webAudioCtx.state === "suspended") {
        webAudioCtx.resume().catch(() => {});
      }

      webMediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
        },
      });
      if (webAudioCtx.state === "suspended") {
        await webAudioCtx.resume();
      }

      const rate = Math.round(webAudioCtx.sampleRate);
      webAudioWs = new WebSocket(
        `${wsProtocol()}//${window.location.host}/ws/audio?rate=${rate}&channels=1&format=pcm_s16le&client=PhoneBrowser`
      );
      webAudioWs.binaryType = "arraybuffer";

      webAudioWs.onopen = async () => {
        try {
          const source = webAudioCtx.createMediaStreamSource(webMediaStream);
          let attachedWorklet = false;

          // Prefer modern AudioWorkletNode (dedicated audio thread; avoids Chrome zero-gain pruning)
          if (webAudioCtx.audioWorklet && typeof AudioWorkletNode !== "undefined") {
            try {
              await webAudioCtx.audioWorklet.addModule("/mic-worklet.js");
              const worklet = new AudioWorkletNode(webAudioCtx, "remoteplus-mic-processor");
              worklet.port.postMessage({ gain: prefs.micGain, muted: liveMicMuted });
              worklet.port.onmessage = (ev) => {
                if (!webAudioWs || webAudioWs.readyState !== WebSocket.OPEN) return;
                const { pcm, rms } = ev.data || {};
                if (pcm && webAudioWs.bufferedAmount < 65536) {
                  webAudioWs.send(pcm);
                }
                if (typeof rms === "number") {
                  vuBarFill.style.width = `${Math.round(rms * 100)}%`;
                }
              };
              source.connect(worklet);
              webAudioNode = worklet;
              attachedWorklet = true;
            } catch (_) {
              attachedWorklet = false;
            }
          }

          // Fallback to ScriptProcessorNode only if AudioWorklet is unavailable
          if (!attachedWorklet) {
            const processor = webAudioCtx.createScriptProcessor(1024, 1, 1);
            // Tiny non-zero gain keeps Chrome from optimizing out the node while staying inaudible
            const silentKeepAlive = webAudioCtx.createGain();
            silentKeepAlive.gain.value = 0.00001;

            processor.onaudioprocess = (ev) => {
              if (!webAudioWs || webAudioWs.readyState !== WebSocket.OPEN) return;
              const input = ev.inputBuffer.getChannelData(0);
              const pcm = new Int16Array(input.length);
              let sumSq = 0;
              for (let i = 0; i < input.length; i++) {
                const sample = liveMicMuted ? 0 : Math.max(-1, Math.min(1, input[i] * prefs.micGain));
                pcm[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
                sumSq += sample * sample;
              }
              if (webAudioWs.bufferedAmount < 65536) {
                webAudioWs.send(pcm.buffer);
              }
              const rms = Math.min(1, Math.sqrt(sumSq / input.length) * 3.5);
              vuBarFill.style.width = `${Math.round(rms * 100)}%`;
            };

            source.connect(processor);
            processor.connect(silentKeepAlive);
            silentKeepAlive.connect(webAudioCtx.destination);
            webAudioNode = processor;
          }

          applyMicUiState("streaming", `Streaming ${Math.round(rate / 1000)} kHz PCM to PC…`);
        } catch (err) {
          stopBrowserLiveMic();
          applyMicUiState("error", err?.message || "Failed to start audio capture");
        }
      };

      webAudioWs.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data);
          if (data.type === "ready" && data.device) {
            applyMicUiState("streaming", `Live -> ${data.device}`);
          } else if (data.type === "stats") {
            const outKhz = data.out_rate ? `${Math.round(data.out_rate / 1000)} kHz` : "";
            const stateLabel = liveMicMuted ? "Muted" : "Live";
            const target = data.paired_mic || data.device || "PC";
            liveMicStatus.textContent = `${stateLabel} -> ${target} · PC receiving ✓ (${outKhz})`;
          } else if (data.type === "error") {
            showToast(data.message || "Audio receiver error", 3200);
            stopBrowserLiveMic();
            applyMicUiState("error", data.message || "Audio receiver error");
          }
        } catch (_) {}
      };

      webAudioWs.onerror = () => {
        stopBrowserLiveMic();
        applyMicUiState("error", "Audio WebSocket disconnected");
      };

      webAudioWs.onclose = () => {
        if (liveMicState === "streaming" || liveMicState === "muted") {
          stopBrowserLiveMic();
          applyMicUiState("idle", "Live mic closed");
        }
      };
    } catch (err) {
      stopBrowserLiveMic();
      applyMicUiState("error", err?.message || "Microphone permission denied");
      showToast(err?.message || "Microphone permission denied", 3000);
    }
  }

  function stopBrowserLiveMic() {
    try { webAudioNode?.disconnect(); } catch (_) {}
    try { webAudioCtx?.close(); } catch (_) {}
    try { webMediaStream?.getTracks().forEach((t) => t.stop()); } catch (_) {}
    try { webAudioWs?.close(); } catch (_) {}
    webAudioNode = null;
    webAudioCtx = null;
    webMediaStream = null;
    webAudioWs = null;
  }

  btnLiveMicToggle.addEventListener("click", toggleLiveMic);
  btnHeaderMic.addEventListener("click", toggleLiveMic);

  btnLiveMicMute.addEventListener("click", () => {
    haptic(12);
    liveMicMuted = !liveMicMuted;
    if (hasAndroidBridge() && typeof window.AndroidBridge.setLiveMicMuted === "function") {
      window.AndroidBridge.setLiveMicMuted(liveMicMuted);
    }
    if (webAudioNode && webAudioNode.port) {
      webAudioNode.port.postMessage({ muted: liveMicMuted });
    }
    sendJson({ type: "mic_control", muted: liveMicMuted, gain: prefs.micGain });
    applyMicUiState(liveMicMuted ? "muted" : "streaming", liveMicMuted ? "Live Mic muted" : "Live Mic streaming");
  });

  micGainSlider.value = String(prefs.micGain);
  micGainVal.textContent = `${prefs.micGain.toFixed(1)}×`;
  micGainSlider.addEventListener("input", () => {
    prefs.micGain = parseFloat(micGainSlider.value);
    localStorage.setItem("rp_mic_gain", String(prefs.micGain));
    micGainVal.textContent = `${prefs.micGain.toFixed(1)}×`;
    if (hasAndroidBridge() && typeof window.AndroidBridge.setLiveMicGain === "function") {
      window.AndroidBridge.setLiveMicGain(prefs.micGain);
    }
    if (webAudioNode && webAudioNode.port) {
      webAudioNode.port.postMessage({ gain: prefs.micGain });
    }
    sendJson({ type: "mic_control", gain: prefs.micGain, muted: liveMicMuted });
  });

  // ==================== DECK MODES, SIDE SWAP & FULLSCREEN LANDSCAPE ====================
  const modeButtons = document.querySelectorAll(".mode-btn");

  function setDeckMode(mode) {
    const valid = ["split", "pad", "keys", "tvmic"].includes(mode) ? mode : "split";
    prefs.deckMode = valid;
    localStorage.setItem("rp_deck_mode", valid);

    modeButtons.forEach((b) => b.classList.toggle("active", b.getAttribute("data-mode") === valid));

    if (valid === "tvmic") {
      deckWorkspace.hidden = true;
      deckTvMic.hidden = false;
      btnSwapSides.hidden = true;
    } else {
      deckTvMic.hidden = true;
      deckWorkspace.hidden = false;
      deckWorkspace.classList.remove("mode-split", "mode-pad", "mode-keys");
      deckWorkspace.classList.add(`mode-${valid}`);
      btnSwapSides.hidden = valid !== "split";
    }
  }

  modeButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      haptic(10);
      setDeckMode(btn.getAttribute("data-mode"));
    });
  });

  function applySwapSides() {
    deckWorkspace.classList.toggle("swapped", prefs.swapSides);
    swapSidesToggle.checked = prefs.swapSides;
    btnSwapSides.classList.toggle("active", prefs.swapSides);
  }

  btnSwapSides.addEventListener("click", () => {
    haptic(10);
    prefs.swapSides = !prefs.swapSides;
    localStorage.setItem("rp_swap_sides", String(prefs.swapSides));
    applySwapSides();
    showToast(prefs.swapSides ? "Touchpad on Left · Keyboard on Right" : "Keyboard on Left · Touchpad on Right");
  });

  swapSidesToggle.addEventListener("change", () => {
    prefs.swapSides = swapSidesToggle.checked;
    localStorage.setItem("rp_swap_sides", String(prefs.swapSides));
    applySwapSides();
  });

  let gateUserBypassed = false;

  function isMobileDevice() {
    return (
      window.matchMedia("(pointer: coarse)").matches ||
      Math.min(window.screen?.width || window.innerWidth, window.screen?.height || window.innerHeight) <= 600
    );
  }

  function isLandscapeNow() {
    return window.innerWidth >= window.innerHeight;
  }

  function supportsFullscreenApi() {
    const el = document.documentElement;
    return Boolean(el.requestFullscreen || el.webkitRequestFullscreen);
  }

  function evaluateLandscapeGate() {
    // Native Android app already locks immersive sensorLandscape automatically
    if (hasAndroidBridge() || !isMobileDevice() || gateUserBypassed) {
      landscapeGate.hidden = true;
      return;
    }

    const inLandscape = isLandscapeNow();
    const inFullscreen = Boolean(document.fullscreenElement || document.webkitFullscreenElement);
    const isStandalonePwa =
      window.matchMedia("(display-mode: fullscreen)").matches ||
      window.matchMedia("(display-mode: standalone)").matches ||
      window.navigator.standalone === true;

    // Require landscape ALWAYS; also prompt for 1-tap fullscreen on Android Chrome browsers on first open
    const needsFullscreenPrompt =
      supportsFullscreenApi() && !inFullscreen && !isStandalonePwa && sessionStorage.getItem("rp_fs_entered") !== "1";

    if (!inLandscape || needsFullscreenPrompt) {
      if (!inLandscape && !supportsFullscreenApi()) {
        gateStatusMsg.innerHTML =
          "Rotate your phone sideways to <strong>Landscape</strong> to unlock the Keyboard &amp; Touchpad Deck.";
      } else {
        gateStatusMsg.innerHTML =
          "Tap anywhere to lock your phone into <strong>Fullscreen Landscape</strong> for the Keyboard &amp; Touchpad Deck.";
      }
      landscapeGate.hidden = false;
    } else {
      landscapeGate.hidden = true;
    }
  }

  async function enterFullscreenLandscape() {
    haptic(12);
    try {
      const el = document.documentElement;
      const req = el.requestFullscreen || el.webkitRequestFullscreen;
      if (req && !document.fullscreenElement && !document.webkitFullscreenElement) {
        await Promise.resolve(req.call(el, { navigationUI: "hide" })).catch(() => req.call(el));
      }
    } catch (_) {}

    try {
      if (screen.orientation && typeof screen.orientation.lock === "function") {
        await screen.orientation.lock("landscape");
      }
    } catch (_) {}

    sessionStorage.setItem("rp_fs_entered", "1");

    // Re-check after orientation settles (~150ms on Android Chrome)
    setTimeout(() => {
      if (isLandscapeNow()) {
        landscapeGate.hidden = true;
      } else {
        gateStatusMsg.innerHTML =
          "Turn your phone physically sideways to <strong>Landscape</strong> (your browser does not allow automatic rotation lock).";
      }
    }, 180);
  }

  async function toggleFullscreenLandscape() {
    haptic(12);
    const fsEl = document.fullscreenElement || document.webkitFullscreenElement;
    if (fsEl) {
      try {
        const exit = document.exitFullscreen || document.webkitExitFullscreen;
        if (exit) await exit.call(document);
      } catch (_) {}
      return;
    }
    await enterFullscreenLandscape();
  }

  gateTapArea.addEventListener("click", (e) => {
    if (e.target === btnGateSkip) return;
    enterFullscreenLandscape();
  });

  btnGateSkip.addEventListener("click", (e) => {
    e.stopPropagation();
    gateUserBypassed = true;
    sessionStorage.setItem("rp_fs_entered", "1");
    landscapeGate.hidden = true;
  });

  window.addEventListener("resize", evaluateLandscapeGate);
  window.addEventListener("orientationchange", evaluateLandscapeGate);
  document.addEventListener("fullscreenchange", evaluateLandscapeGate);

  btnFullscreen.addEventListener("click", toggleFullscreenLandscape);
  btnHintLandscape.addEventListener("click", enterFullscreenLandscape);
  if (hasAndroidBridge()) {
    btnFullscreen.hidden = true; // Android native shell already runs immersive sensorLandscape
  }

  // Static key buttons (D-Pad, TV controls, Settings vol buttons)
  document.querySelectorAll("[data-key]").forEach((btn) => {
    btn.addEventListener("click", () => sendKey(btn.getAttribute("data-key")));
  });

  // Settings Controls
  sensitivitySlider.value = String(prefs.sensitivity);
  sensitivityVal.textContent = `${prefs.sensitivity.toFixed(1)}×`;
  scrollSpeedSlider.value = String(prefs.scrollSpeed);
  scrollSpeedVal.textContent = `${prefs.scrollSpeed.toFixed(1)}×`;
  naturalScrollToggle.checked = prefs.naturalScroll;
  autoEnterDictation.checked = prefs.autoEnterDictation;

  btnSettingsToggle.addEventListener("click", () => {
    imeOverlay.hidden = true;
    appEditorDrawer.hidden = true;
    btnQuickIme.classList.remove("active");
    const open = settingsPopover.hidden;
    settingsPopover.hidden = !open;
    btnSettingsToggle.classList.toggle("active", open);
  });

  $("btnSettingsClose").addEventListener("click", () => {
    settingsPopover.hidden = true;
    btnSettingsToggle.classList.remove("active");
  });

  sensitivitySlider.addEventListener("input", () => {
    prefs.sensitivity = parseFloat(sensitivitySlider.value);
    localStorage.setItem("rp_sensitivity", String(prefs.sensitivity));
    sensitivityVal.textContent = `${prefs.sensitivity.toFixed(1)}×`;
  });

  scrollSpeedSlider.addEventListener("input", () => {
    prefs.scrollSpeed = parseFloat(scrollSpeedSlider.value);
    localStorage.setItem("rp_scroll_speed", String(prefs.scrollSpeed));
    scrollSpeedVal.textContent = `${prefs.scrollSpeed.toFixed(1)}×`;
  });

  naturalScrollToggle.addEventListener("change", () => {
    prefs.naturalScroll = naturalScrollToggle.checked;
    localStorage.setItem("rp_natural_scroll", String(prefs.naturalScroll));
  });

  autoEnterDictation.addEventListener("change", () => {
    prefs.autoEnterDictation = autoEnterDictation.checked;
    localStorage.setItem("rp_auto_enter_dict", String(prefs.autoEnterDictation));
  });

  // Android Device Switcher
  if (hasAndroidBridge()) {
    btnSwitchDevice.hidden = false;
    btnSwitchDevice.addEventListener("click", () => {
      haptic(12);
      window.AndroidBridge.openDevicePicker();
    });
  }

  // Register Service Worker
  if ("serviceWorker" in navigator && !hasAndroidBridge()) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  // Boot UI & WebSocket
  renderKeyboard();
  applySwapSides();
  updateHttpsMicBanner();
  const initialMode = window.location.hash === "#tvmic" ? "tvmic" : prefs.deckMode;
  setDeckMode(initialMode);
  evaluateLandscapeGate();
  connectWebSocket();
})();
