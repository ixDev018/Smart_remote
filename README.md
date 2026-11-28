# RemotePlus — Wi-Fi Virtual Touchpad, Keyboard & Dual Virtual Mic Remote

Turn your Android phone (or any mobile browser) into a low-latency **Wi-Fi virtual touchpad, virtual keyboard, speech-to-text remote, and live virtual microphone** for your Windows 11 or Linux PC — with zero-config Iriun-style Wi-Fi device discovery.

> **Phase 1 (Current):** Standalone Lightweight Android Remote (`android-remote/`) + Mobile-First PWA (`tv-box-host/web_remote/`) + Lightweight Headless Cross-Platform PC Receiver (`tv-box-host/`).
> **Phase 2 (Next):** Attach the PyQt6 10-foot TV Box Launcher UI directly onto `tv-box-host/server.py` (protocol and remote app are already 100% compatible).

---

## Project Directory Structure

```text
RemotePlus/
├── android-remote/                              # Lightweight Native Kotlin Android App (~2–3 MB APK)
│   ├── settings.gradle.kts
│   ├── build.gradle.kts
│   ├── gradle.properties
│   └── app/
│       ├── build.gradle.kts
│       ├── proguard-rules.pro
│       └── src/main/
│           ├── AndroidManifest.xml
│           ├── java/com/remoteplus/remote/
│           │   ├── MainActivity.kt              # Native Device Hub + Fullscreen WebView + Vol Keys + WakeLock
│           │   ├── NsdDiscoveryHelper.kt        # Dual mDNS (_linuxtv._tcp.) + UDP :8766 Wi-Fi discovery
│           │   ├── DeviceModels.kt              # Discovered / Saved PC device model
│           │   ├── DeviceStore.kt               # Remembers paired PCs + auto-connect preference
│           │   ├── HostProbe.kt                 # Fast /api/info health, OS, mic readiness & RTT latency probe
│           │   ├── VirtualMicStreamer.kt        # Native AudioRecord 48kHz PCM -> WS /ws/audio + VU meter
│           │   ├── RemoteJsBridge.kt            # @JavascriptInterface (STT, Live Mic, Haptics, Switch Device)
│           │   └── DeviceAdapter.kt             # RecyclerView adapter for online/saved PC cards
│           └── res/                             # Dark OLED layouts, drawables, LAN network security config
│
└── tv-box-host/                                 # Cross-Platform PC Receiver Host (Windows 11 + Linux)
    ├── main.py                                  # CLI launcher + terminal QR code + discovery lifecycle
    ├── server.py                                # FastAPI HTTP PWA + /api/info + WS /ws + WS /ws/audio
    ├── discovery.py                             # Zeroconf mDNS (_linuxtv._tcp.local.) + UDP :8766 responder
    ├── input_controller.py                      # Windows pynput / Linux X11 pynput / Linux Wayland uinput+ydotool
    ├── audio_receiver.py                        # Live Virtual Mic PCM sink (VB-Cable on Win / PipeWire on Linux)
    ├── apps.json                                # TV app launcher tiles synced to remote on connect
    ├── requirements.txt                         # Cross-platform Python deps (Linux-only guarded)
    ├── web_remote/                              # Mobile-first PWA served at / and inside Android WebView
    │   ├── index.html
    │   ├── style.css
    │   ├── app.js
    │   ├── manifest.json
    │   ├── sw.js
    │   └── icon.svg
    └── tests/
        └── test_server.py                       # Automated protocol, discovery & audio stream test suite
```

---

## Key Features Implemented

### 1. Iriun-Style Wi-Fi Device Discovery ("Knows Devices")
- **Dual-Engine Auto-Discovery:** Combines **mDNS/Zeroconf** (`_linuxtv._tcp.local.` with `WifiManager.MulticastLock`, supporting both Android 14+ `registerServiceInfoCallback` and Android 8–13 queued `resolveService`) AND a **UDP LAN broadcast beacon (`UDP :8766`)** so PCs appear instantly even on routers that throttle multicast.
- **Persistent Device Memory:** Saves paired PCs by stable machine ID, automatically probes saved devices via `GET /api/info` for online status + ping latency (`ms`) + virtual mic readiness, supports **Auto-connect to last PC**, switching devices anytime, and manual IP fallback.

### 2. Virtual Touchpad & Keyboard
- **Touchpad:** rAF-batched 1-finger move with gentle velocity acceleration & sub-pixel fractional accumulation on the host, tap-to-click, double-tap-and-hold drag lock, 2-finger tap right-click, 2-finger vertical/horizontal scroll, plus dedicated Left (hold-to-drag) / Middle / Right soft buttons.
- **Keyboard:** Instant **Live Keys** mode (Gboard/IME-safe real-time keystroke streaming), **Compose & Send** bar, and one-tap editing/system/media shortcuts (`Esc`, `Tab`, `Bksp`, `Enter`, `Win`, `Alt+Tab`, `Ctrl+C/V/A/Z`, arrows, media keys).
- **D-Pad & TV Controls:** Circular D-Pad, `Back`, `Home`, hardware Android volume rocker intercept (`KEYCODE_VOLUME_UP` / `KEYCODE_VOLUME_DOWN`), and synced `apps.json` quick-launch tiles.

### 3. Dual Virtual Microphone
- **Speech-to-Text Dictation:** Uses native Android `RecognizerIntent.ACTION_RECOGNIZE_SPEECH` via `window.AndroidBridge.startVoiceInput()` (works over local HTTP with zero HTTPS warnings, with Web Speech API fallback in desktop/mobile browsers).
- **Live Virtual Microphone Audio Streaming:** Streams low-latency 48 kHz 16-bit mono PCM (with hardware AEC + Noise Suppression) from Android `AudioRecord` over `WS /ws/audio` into your PC's virtual audio device (with real-time VU level meter, gain slider, and mute toggle).

---

## Quick Start — Windows 11 Double-Click App (`RemotePlus.exe` + Docker)

**Option 3 Hybrid Mode** lets **Docker** manage all web/server/TLS dependencies (`FastAPI`, `Uvicorn`, `cryptography`, `qrcode`, PWA UI) inside `remoteplus-server`, while **`RemotePlus.exe`** runs quietly in your Windows System Tray as the launcher, Wi-Fi discovery broadcaster, and native Windows hardware bridge (mouse/keyboard `pynput`, verified WASAPI wireless mic, and desktop browser launching):

1. Ensure **Docker Desktop** is installed on Windows 11.
2. Allow local Wi-Fi ports once in Admin PowerShell (see Firewall commands below).
3. **Double-click `RemotePlus.exe`** in the root folder (`d:\repoD\RemotePlus\RemotePlus.exe`):
   - Automatically starts Docker (`docker compose up -d`), detects your real Wi-Fi IP, starts Wi-Fi mDNS/UDP discovery, connects the hardware bridge, and pops open the **Pairing Wizard & Scannable QR Code** (`http://127.0.0.1:8765/setup`)!
   - Right-click the **RemotePlus** icon in your taskbar tray anytime to reopen the QR Wizard, verify your wireless mic loopback, rebuild Docker, or quit (which stops the Docker container cleanly).
4. To rebuild `RemotePlus.exe` after editing launcher code:
   ```powershell
   .\desktop-launcher\build_exe.ps1
   ```

---

## Setup & Running — Standalone Python Mode (Windows 11 PowerShell)

### 1. Create Virtual Environment & Install Dependencies
```powershell
cd d:\repoD\RemotePlus\tv-box-host
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Allow Local Wi-Fi Ports in Windows Firewall (Run PowerShell as Administrator)
```powershell
# HTTP + WebSocket Remote Control (TCP 8765)
New-NetFirewallRule -DisplayName "RemotePlus Host (TCP 8765)" -Direction Inbound -Protocol TCP -LocalPort 8765 -Profile Private -Action Allow

# HTTPS + WSS Local Endpoint for Phone Browser Microphone Access (TCP 8443)
New-NetFirewallRule -DisplayName "RemotePlus HTTPS Mic (TCP 8443)" -Direction Inbound -Protocol TCP -LocalPort 8443 -Profile Private -Action Allow

# Fast Wi-Fi LAN Device Discovery Beacon (UDP 8766)
New-NetFirewallRule -DisplayName "RemotePlus Discovery (UDP 8766)" -Direction Inbound -Protocol UDP -LocalPort 8766 -Profile Private -Action Allow
```

### 3. Virtual Microphone Setup on Windows 11 (Optional — for Live Mic Audio)
1. Install the free **[VB-Audio Virtual Cable](https://vb-audio.com/Cable/)** and reboot once.
2. Verify RemotePlus detects it:
   ```powershell
   python main.py --list-audio
   ```
   You should see `CABLE Input (VB-Audio Virtual Cable) [VIRTUAL CABLE DETECTED]`.
3. In Windows Sound Settings / Discord / Zoom / OBS, select **`CABLE Output (VB-Audio Virtual Cable)`** as your Microphone input!
4. *Quick test without installing VB-Cable:* pass `--audio-monitor` to hear your phone mic directly through your PC speakers/headphones.

### 4. Start the PC Receiver
```powershell
python main.py
```
- **Phone browser (zero install):** Scan the terminal QR code or open `http://<your-pc-ip>:8765`.
- **Android app:** Launch RemotePlus — your Windows PC appears automatically on Wi-Fi!

### 5. Run Automated Tests
```powershell
pytest -v
```

---

## Setup & Running — Linux (X11 & Wayland)

### 1. Install System Packages & Python Virtual Environment
```bash
cd tv-box-host
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Wayland Input Permissions (only needed on Wayland; X11 uses `pynput` out of the box)
```bash
# Option A: Allow python-uinput access to /dev/uinput
sudo usermod -aG input "$USER"
echo 'KERNEL=="uinput", GROUP="input", MODE="0660"' | sudo tee /etc/udev/rules.d/99-remoteplus-uinput.rules
sudo udevadm control --reload-rules && sudo udevadm trigger

# Option B: Or install ydotool as automatic fallback
# sudo apt install ydotool   # Debian/Ubuntu
# sudo pacman -S ydotool     # Arch
```

### 3. Live Virtual Microphone on Linux (PipeWire / PulseAudio)
- RemotePlus **automatically creates** a virtual microphone named **`RemotePlus_Virtual_Mic`** via `pactl` (`module-null-sink` + `module-remap-source`) on startup and cleans it up on exit — zero kernel drivers required!
- Select **`RemotePlus_Virtual_Mic`** as your microphone in Discord, Chrome, OBS, or GNOME/KDE Sound Settings.

### 4. Open Firewall Ports (if UFW / firewalld is enabled)
```bash
# UFW (Ubuntu / Debian)
sudo ufw allow 8765/tcp
sudo ufw allow 8766/udp
sudo ufw allow 5353/udp
```

### 5. Start the Host
```bash
python main.py
```

---

## Building & Installing the Android Remote App (`android-remote/`)

### Option A: Android Studio (Simplest)
1. Open `d:\repoD\RemotePlus\android-remote` in **Android Studio** (Ladybug / 2024.2+ with JDK 17+ and Android SDK 35).
2. Connect your Android phone via USB (with USB Debugging enabled) and click **Run** (or **Build → Build APK(s)**).

### Option B: Command Line (with Android SDK & Gradle installed)
```powershell
cd d:\repoD\RemotePlus\android-remote
gradle assembleDebug
adb install -r app\build\outputs\apk\debug\app-debug.apk
```
*(For a ~2 MB minified release APK: `gradle assembleRelease`.)*
#   S m a r t _ r e m o t e  
 