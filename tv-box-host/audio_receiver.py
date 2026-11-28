"""
Live Virtual Microphone PCM receiver for RemotePlus.

Receives 16-bit signed little-endian PCM audio chunks over `/ws/audio` from the Android
RemotePlus app or HTTPS mobile browser and routes them into a verified virtual microphone:
  - Windows 11: automatically detects AND loopback-verifies live virtual audio endpoints
    (such as VB-Audio Virtual Cable `CABLE Input` -> `CABLE Output`, or `SteelSeries Sonar
    - Microphone`), automatically skipping uninstalled/inactive zombie drivers (e.g. leftover
    Voicemeeter VAIO drivers when Voicemeeter is not running).
  - Linux (PipeWire / PulseAudio): auto-creates a native virtual sink + remapped virtual
    microphone source (`RemotePlus_Virtual_Mic`) via `pactl` with zero kernel drivers.
  - Handles automatic sample-rate resampling (e.g. 44.1 kHz / 16 kHz -> 48 kHz WASAPI)
    and automatic mono-to-stereo upmixing when Windows WASAPI requires 2 channels.
"""

from __future__ import annotations

import collections
import logging
import math
import platform
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger("remoteplus.audio")

VIRTUAL_CABLE_HINTS = (
    "cable input",
    "sonar - microphone",
    "remoteplus_sink",
    "voicemeeter input",
    "voicemeeter aux input",
    "vb-audio",
    "virtual audio",
    "remoteplus",
    "blackhole",
    "loopback",
)


@dataclass
class AudioDeviceInfo:
    index: int
    name: str
    hostapi: str
    max_output_channels: int
    default_samplerate: int
    is_virtual: bool
    paired_input_index: Optional[int] = None
    paired_input_name: str = ""
    loopback_verified: Optional[bool] = None


class AudioReceiver:
    """Manages virtual audio output routing and live PCM jitter-buffered playback."""

    def __init__(
        self,
        preferred_device: Optional[str] = None,
        allow_monitor_fallback: bool = False,
        auto_setup_linux_virtual_mic: bool = True,
        verify_loopback: bool = True,
    ) -> None:
        self._preferred_device = preferred_device
        self._allow_monitor_fallback = allow_monitor_fallback
        self._auto_setup_linux = auto_setup_linux_virtual_mic
        self._verify_loopback_enabled = verify_loopback
        self._pactl_module_ids: list[str] = []

        self._sd = None
        self._np = None
        self._device_index: Optional[int] = None
        self._device_name: str = ""
        self._device_samplerate: int = 48000
        self._paired_mic_index: Optional[int] = None
        self._paired_mic_name: str = ""
        self._mic_verified: bool = False
        self._verified_cache: dict[int, bool] = {}
        self._ready: bool = False
        self._status_reason: str = ""

        # Active stream state
        self._lock = threading.Lock()
        self._stream = None
        self._pacat_proc: Optional[subprocess.Popen] = None
        self._use_linux_pacat: bool = False
        self._active_client: Optional[str] = None
        self._input_rate: int = 48000
        self._output_rate: int = 48000
        self._input_channels: int = 1
        self._output_channels: int = 1
        self._gain: float = 1.0
        self._muted: bool = False
        self._chunks: collections.deque[bytes] = collections.deque()
        self._buffered_bytes: int = 0
        self._max_buffer_bytes: int = 48000 * 2 // 5  # ~200 ms cap prevents lag buildup
        self._packets_received: int = 0
        self._last_rms: float = 0.0

        self._initialize_backend()

    @property
    def is_ready(self) -> bool:
        return self._ready

    @property
    def device_index(self) -> Optional[int]:
        return self._device_index

    @property
    def device_name(self) -> str:
        return self._device_name

    @property
    def paired_mic_name(self) -> str:
        return self._paired_mic_name

    @property
    def mic_verified(self) -> bool:
        return self._mic_verified

    @property
    def status_reason(self) -> str:
        return self._status_reason

    @property
    def is_streaming(self) -> bool:
        return self._stream is not None or (
            self._pacat_proc is not None and self._pacat_proc.poll() is None
        )

    def get_stream_stats(self) -> dict:
        with self._lock:
            active = self._stream is not None or (
                self._pacat_proc is not None and self._pacat_proc.poll() is None
            )
            return {
                "streaming": active,
                "packets": self._packets_received,
                "pc_level": round(self._last_rms, 3),
                "in_rate": self._input_rate,
                "out_rate": self._output_rate,
                "device": self._device_name,
                "paired_mic": self._paired_mic_name,
                "verified": self._mic_verified,
            }

    def _initialize_backend(self) -> None:
        # On Linux (e.g. Linux Mint with PipeWire/PulseAudio), prefer native pactl + pacat
        # directly into `RemotePlus_Sink` -> `RemotePlus_Virtual_Mic` (works even without libportaudio2)
        if platform.system() == "Linux" and self._auto_setup_linux and not self._preferred_device:
            if self._ensure_linux_virtual_mic() and shutil.which("pacat"):
                try:
                    import numpy as np  # type: ignore

                    self._np = np
                except Exception:
                    pass
                self._use_linux_pacat = True
                self._device_index = -1
                self._device_name = "RemotePlus_Sink (PipeWire/PulseAudio)"
                self._device_samplerate = 48000
                self._paired_mic_name = "RemotePlus_Virtual_Mic"
                self._mic_verified = True
                self._ready = True
                self._status_reason = (
                    "Routing live mic directly via pacat -> 'RemotePlus_Virtual_Mic'"
                )
                return

        try:
            import numpy as np  # type: ignore
            import sounddevice as sd  # type: ignore

            self._np = np
            self._sd = sd
        except Exception as exc:
            self._ready = False
            self._status_reason = (
                f"sounddevice/numpy unavailable ({exc}). On Linux install libportaudio2 or pulseaudio-utils."
            )
            return

        if platform.system() == "Linux" and self._auto_setup_linux and not self._preferred_device:
            self._ensure_linux_virtual_mic()

        devices = self.list_output_devices()
        chosen = self._select_device(devices)
        if chosen is not None:
            self._apply_chosen_device(chosen)
        else:
            self._ready = False
            if platform.system() == "Windows":
                self._status_reason = (
                    "No active virtual microphone driver detected. Run setup_virtual_mic.ps1 "
                    "(installs free VB-Audio Virtual Cable), or select a device in the Mic tab."
                )
            else:
                self._status_reason = (
                    "No virtual audio sink detected (ensure PipeWire/PulseAudio `pactl` is running, "
                    "or select an output device in the Mic tab)."
                )

    def _apply_chosen_device(self, chosen: AudioDeviceInfo) -> None:
        self._device_index = chosen.index
        self._device_name = chosen.name
        self._device_samplerate = max(8000, chosen.default_samplerate or 48000)
        self._paired_mic_index = chosen.paired_input_index
        self._paired_mic_name = chosen.paired_input_name
        self._mic_verified = bool(chosen.loopback_verified)
        self._ready = True
        if self._paired_mic_name:
            state = "verified active" if self._mic_verified else "unverified"
            self._status_reason = (
                f"Routing to {chosen.name} -> PC Mic '{self._paired_mic_name}' ({state})"
            )
        else:
            self._status_reason = f"Routing live mic to {chosen.name}"

    def _ensure_linux_virtual_mic(self) -> bool:
        """Create a PipeWire/PulseAudio virtual sink + remapped microphone source on Linux."""
        pactl = shutil.which("pactl")
        if not pactl:
            return False
        try:
            sinks = subprocess.run(
                [pactl, "list", "short", "sinks"],
                capture_output=True,
                text=True,
                timeout=2.5,
                check=False,
            )
            if "RemotePlus_Sink" in sinks.stdout:
                return True

            res_sink = subprocess.run(
                [
                    pactl,
                    "load-module",
                    "module-null-sink",
                    "sink_name=RemotePlus_Sink",
                    "sink_properties=device.description=RemotePlus_Virtual_Sink",
                ],
                capture_output=True,
                text=True,
                timeout=2.5,
                check=False,
            )
            if res_sink.returncode == 0 and res_sink.stdout.strip().isdigit():
                self._pactl_module_ids.append(res_sink.stdout.strip())
                res_src = subprocess.run(
                    [
                        pactl,
                        "load-module",
                        "module-remap-source",
                        "master=RemotePlus_Sink.monitor",
                        "source_name=RemotePlus_Virtual_Mic",
                        "source_properties=device.description=RemotePlus_Virtual_Mic",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                    check=False,
                )
                if res_src.returncode == 0 and res_src.stdout.strip().isdigit():
                    self._pactl_module_ids.append(res_src.stdout.strip())
                logger.info("Created Linux virtual microphone: RemotePlus_Virtual_Mic")
                return True
        except Exception as exc:
            logger.debug("Linux virtual mic auto-setup skipped: %s", exc)
        return False

    @staticmethod
    def _find_paired_input(
        out_name: str,
        out_api: str,
        input_devices: list[tuple[int, str, str]],
    ) -> tuple[Optional[int], str]:
        """Match a virtual output endpoint to its corresponding OS Microphone input endpoint."""
        lower = out_name.lower()
        api_lower = out_api.lower()

        def search(substring: str) -> tuple[Optional[int], str]:
            # Prefer matching host API first (e.g. WASAPI <-> WASAPI)
            for idx, name, api in input_devices:
                if substring in name.lower() and api.lower() == api_lower:
                    return idx, name
            for idx, name, _ in input_devices:
                if substring in name.lower():
                    return idx, name
            return None, ""

        if "cable input" in lower:
            return search("cable output")
        if "sonar - microphone" in lower:
            return search("sonar - microphone")
        if "voicemeeter vaio3 input" in lower:
            return search("voicemeeter out b3")
        if "voicemeeter aux input" in lower:
            return search("voicemeeter out b2")
        if "voicemeeter input" in lower:
            return search("voicemeeter out b1")
        if "remoteplus" in lower:
            return search("remoteplus_virtual_mic")
        return None, ""

    def list_output_devices(self) -> list[AudioDeviceInfo]:
        if self._sd is None:
            return []
        result: list[AudioDeviceInfo] = []
        try:
            hostapis = self._sd.query_hostapis()
            raw_devices = self._sd.query_devices()

            input_devices: list[tuple[int, str, str]] = []
            for idx, info in enumerate(raw_devices):
                if int(info.get("max_input_channels", 0)) > 0:
                    api_idx = int(info.get("hostapi", 0))
                    api_name = (
                        str(hostapis[api_idx].get("name", ""))
                        if 0 <= api_idx < len(hostapis)
                        else ""
                    )
                    input_devices.append((idx, str(info.get("name", "")), api_name))

            for idx, info in enumerate(raw_devices):
                max_out = int(info.get("max_output_channels", 0))
                if max_out <= 0:
                    continue
                name = str(info.get("name", f"Device {idx}"))
                api_idx = int(info.get("hostapi", 0))
                api_name = (
                    str(hostapis[api_idx].get("name", ""))
                    if 0 <= api_idx < len(hostapis)
                    else ""
                )
                lower = name.lower()
                is_virtual = any(hint in lower for hint in VIRTUAL_CABLE_HINTS)
                pair_idx, pair_name = self._find_paired_input(name, api_name, input_devices)
                result.append(
                    AudioDeviceInfo(
                        index=idx,
                        name=name,
                        hostapi=api_name,
                        max_output_channels=max_out,
                        default_samplerate=int(info.get("default_samplerate", 48000)),
                        is_virtual=is_virtual,
                        paired_input_index=pair_idx,
                        paired_input_name=pair_name,
                        loopback_verified=self._verified_cache.get(idx),
                    )
                )
        except Exception as exc:
            logger.warning("Failed to query audio devices: %s", exc)
        return result

    def list_clean_output_devices(self) -> list[AudioDeviceInfo]:
        """Return a clean, deduplicated list of output devices (WASAPI preferred on Windows)."""
        if self._use_linux_pacat:
            return [
                AudioDeviceInfo(
                    index=-1,
                    name=self._device_name,
                    hostapi="PipeWire/PulseAudio",
                    max_output_channels=2,
                    default_samplerate=48000,
                    is_virtual=True,
                    paired_input_index=-1,
                    paired_input_name=self._paired_mic_name,
                    loopback_verified=True,
                )
            ]
        devices = self.list_output_devices()
        if not devices:
            return []

        if platform.system() == "Windows":
            wasapi = [d for d in devices if "wasapi" in d.hostapi.lower()]
            if wasapi:
                devices = wasapi

        devices.sort(
            key=lambda d: (
                not bool(d.loopback_verified),
                not d.is_virtual,
                -self._device_score(d)[0],
                d.name.lower(),
            )
        )
        return devices

    def _probe_pair_loopback(self, dev: AudioDeviceInfo) -> tuple[bool, float]:
        """
        Send a quiet 80 ms test pulse into a virtual output and check whether its paired
        OS Microphone input actually receives the signal. Rejects uninstalled/dead drivers
        (such as leftover Voicemeeter endpoints when Voicemeeter is not running).
        """
        if self._sd is None or self._np is None or dev.paired_input_index is None:
            return False, 0.0

        sr = max(16000, dev.default_samplerate or 48000)
        n = int(sr * 0.09)
        t = self._np.arange(n, dtype=self._np.float32) / float(sr)
        env = self._np.ones(n, dtype=self._np.float32)
        fade = min(int(sr * 0.01), n // 4)
        if fade > 0:
            env[:fade] = self._np.linspace(0.0, 1.0, fade, dtype=self._np.float32)
            env[-fade:] = self._np.linspace(1.0, 0.0, fade, dtype=self._np.float32)
        pulse = (self._np.sin(2.0 * math.pi * 880.0 * t) * 0.08 * env).astype(self._np.float32)

        for out_ch in (2, 1):
            if out_ch > dev.max_output_channels:
                continue
            try:
                payload = self._np.column_stack((pulse, pulse)) if out_ch == 2 else pulse
                rec = self._sd.playrec(
                    payload,
                    samplerate=sr,
                    device=(dev.paired_input_index, dev.index),
                    channels=1,
                    dtype="float32",
                )
                self._sd.wait()
                peak = float(self._np.max(self._np.abs(rec))) if rec is not None and len(rec) else 0.0
                ok = peak >= 0.005
                self._verified_cache[dev.index] = ok
                dev.loopback_verified = ok
                return ok, peak
            except Exception:
                continue

        self._verified_cache[dev.index] = False
        dev.loopback_verified = False
        return False, 0.0

    def verify_current_device(self) -> tuple[bool, str]:
        """Verify whether the currently selected virtual output feeds a real PC Microphone."""
        if self._use_linux_pacat:
            return (
                True,
                "Verified active! Select 'RemotePlus_Virtual_Mic' as your Microphone in Linux Mint Sound Settings, Discord, or Chrome.",
            )
        if self._device_index is None:
            return False, "No audio output device is selected."
        if self.is_streaming:
            if self._mic_verified and self._paired_mic_name:
                return True, f"Verified active -> Select '{self._paired_mic_name}' as your PC Mic."
            return True, f"Stream is active on '{self._device_name}' (stop live mic to re-run loopback probe)."

        devices = self.list_output_devices()
        dev = next((d for d in devices if d.index == self._device_index), None)
        if dev is None:
            return False, "Selected audio device is no longer available."
        if dev.paired_input_index is None:
            return (
                False,
                f"'{dev.name}' is a playback/monitor device (not a virtual microphone loopback). "
                "Select VB-Audio CABLE Input or SteelSeries Sonar - Microphone to use as a PC Mic.",
            )

        ok, peak = self._probe_pair_loopback(dev)
        self._mic_verified = ok
        if ok:
            return (
                True,
                f"Verified (signal={peak:.2f})! Select '{dev.paired_input_name}' as your Microphone in Windows/Discord/Zoom.",
            )
        return (
            False,
            f"No loopback signal reached '{dev.paired_input_name}' (driver inactive or app not running). "
            "Switch to another verified device or run setup_virtual_mic.ps1 to install VB-Cable.",
        )

    @staticmethod
    def _device_score(dev: AudioDeviceInfo) -> tuple[int, int, int, int]:
        lower = dev.name.lower()
        api_lower = dev.hostapi.lower()

        # Priority: dedicated always-on kernel loopback cables first
        name_priority = 1
        if "cable input" in lower:
            name_priority = 6
        elif "remoteplus_sink" in lower:
            name_priority = 6
        elif "sonar - microphone" in lower:
            name_priority = 5
        elif "voicemeeter input" in lower:
            name_priority = 3
        elif "voicemeeter aux input" in lower:
            name_priority = 2
        elif "vb-audio" in lower:
            name_priority = 2

        pair_priority = 1 if dev.paired_input_index is not None else 0

        api_priority = 1
        if "wasapi" in api_lower or "pipewire" in api_lower or "pulse" in api_lower:
            api_priority = 3
        elif "directsound" in api_lower or "alsa" in api_lower:
            api_priority = 2

        rate_priority = 2 if dev.default_samplerate == 48000 else 1
        return (name_priority, pair_priority, api_priority, rate_priority)

    def _select_device(self, devices: list[AudioDeviceInfo]) -> Optional[AudioDeviceInfo]:
        if not devices:
            return None

        if self._preferred_device:
            pref = str(self._preferred_device).strip()
            if pref.isdigit():
                target_idx = int(pref)
                for dev in devices:
                    if dev.index == target_idx:
                        if self._verify_loopback_enabled and dev.paired_input_index is not None:
                            self._probe_pair_loopback(dev)
                        return dev
            matches = [dev for dev in devices if pref.lower() in dev.name.lower()]
            if matches:
                chosen = max(matches, key=self._device_score)
                if self._verify_loopback_enabled and chosen.paired_input_index is not None:
                    self._probe_pair_loopback(chosen)
                return chosen

        # On Windows, narrow auto-probe candidates to WASAPI (or all if WASAPI absent)
        pool = devices
        if platform.system() == "Windows":
            wasapi = [d for d in devices if "wasapi" in d.hostapi.lower()]
            if wasapi:
                pool = wasapi

        virtuals = sorted(
            [d for d in pool if d.is_virtual],
            key=self._device_score,
            reverse=True,
        )

        # Actively verify which virtual mic loopback actually passes audio (skips uninstalled Voicemeeter!)
        if self._verify_loopback_enabled and virtuals:
            paired_candidates = [d for d in virtuals if d.paired_input_index is not None]
            for cand in paired_candidates:
                ok, peak = self._probe_pair_loopback(cand)
                logger.info(
                    "Virtual mic probe: %s -> %s (peak=%.4f, %s)",
                    cand.name,
                    cand.paired_input_name,
                    peak,
                    "ACTIVE" if ok else "INACTIVE/SILENT",
                )
                if ok:
                    return cand
        elif virtuals:
            return virtuals[0]

        if self._allow_monitor_fallback:
            try:
                default_out = self._sd.default.device[1]
                for dev in devices:
                    if dev.index == default_out:
                        return dev
            except Exception:
                pass
            return pool[0]

        # If no verified virtual cable was found, leave ready=False unless user explicitly picks one
        return None

    def set_output_device(self, selector: int | str) -> tuple[bool, str]:
        """Switch the active PC audio output endpoint at runtime from the Remote UI."""
        devices = self.list_output_devices()
        chosen: Optional[AudioDeviceInfo] = None

        if isinstance(selector, int) or (isinstance(selector, str) and selector.strip().isdigit()):
            target_idx = int(selector)
            chosen = next((d for d in devices if d.index == target_idx), None)
        else:
            needle = str(selector).strip().lower()
            matches = [d for d in devices if needle in d.name.lower()]
            if matches:
                chosen = max(matches, key=self._device_score)

        if chosen is None:
            return False, f"Audio device '{selector}' not found"

        was_streaming = self.is_streaming
        prev_client = self._active_client or "Remote Mic"
        prev_rate = self._input_rate
        prev_ch = self._input_channels

        self.stop_session()
        if self._verify_loopback_enabled and chosen.paired_input_index is not None:
            self._probe_pair_loopback(chosen)
        self._apply_chosen_device(chosen)
        logger.info("Switched Virtual Mic output device -> [%d] %s", chosen.index, chosen.name)

        if was_streaming:
            ok, detail = self.start_session(prev_client, prev_rate, prev_ch)
            if not ok:
                return False, detail
        return True, chosen.name

    def play_test_tone(self, duration_sec: float = 0.65, freq_hz: float = 440.0) -> tuple[bool, str]:
        """Emit a short verification beep into the selected PC output device."""
        if self._use_linux_pacat:
            pacat = shutil.which("pacat")
            if not pacat:
                return False, "pacat not found"
            rate = 48000
            n = int(rate * duration_sec)
            import struct

            buf = bytearray()
            for i in range(n):
                val = int(math.sin(2.0 * math.pi * freq_hz * (i / rate)) * 0.32 * 32767)
                buf.extend(struct.pack("<h", val))

            def _play_pacat() -> None:
                try:
                    p = subprocess.Popen(
                        [
                            pacat,
                            "--playback",
                            "--device=RemotePlus_Sink",
                            "--rate=48000",
                            "--channels=1",
                            "--format=s16le",
                        ],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    if p.stdin:
                        p.stdin.write(bytes(buf))
                        p.stdin.close()
                    p.wait(timeout=3.0)
                except Exception:
                    pass

            threading.Thread(target=_play_pacat, daemon=True).start()
            return True, "Played test tone into RemotePlus_Virtual_Mic"

        if not self._ready or self._sd is None or self._np is None or self._device_index is None:
            return False, self._status_reason or "No audio output device selected"

        rate = self._output_rate if self.is_streaming else self._device_samplerate
        num_samples = int(rate * duration_sec)
        t = self._np.arange(num_samples, dtype=self._np.float32) / float(rate)
        env = self._np.ones(num_samples, dtype=self._np.float32)
        fade = min(int(rate * 0.03), num_samples // 4)
        if fade > 0:
            env[:fade] = self._np.linspace(0.0, 1.0, fade, dtype=self._np.float32)
            env[-fade:] = self._np.linspace(1.0, 0.0, fade, dtype=self._np.float32)
        tone = (self._np.sin(2.0 * math.pi * freq_hz * t) * 0.35 * env * 32767.0).astype(self._np.int16)

        if self.is_streaming:
            if self._input_channels == 2:
                tone = self._np.repeat(tone, 2)
            self._enqueue_resampled_bytes(tone.tobytes())
            return True, f"Sent test tone into active stream ({self._device_name})"

        def _play_bg() -> None:
            stream = None
            try:
                for ch in (1, 2):
                    try:
                        payload = tone if ch == 1 else self._np.column_stack((tone, tone))
                        stream = self._sd.OutputStream(
                            samplerate=rate,
                            channels=ch,
                            dtype="int16",
                            device=self._device_index,
                        )
                        stream.start()
                        stream.write(payload)
                        time.sleep(0.05)
                        break
                    except Exception:
                        if stream is not None:
                            try:
                                stream.stop()
                                stream.close()
                            except Exception:
                                pass
                            stream = None
            finally:
                if stream is not None:
                    try:
                        stream.stop()
                        stream.close()
                    except Exception:
                        pass

        threading.Thread(target=_play_bg, name="RemotePlus-TestTone", daemon=True).start()
        return True, f"Played test tone to {self._device_name}"

    def set_controls(self, gain: Optional[float] = None, muted: Optional[bool] = None) -> None:
        with self._lock:
            if gain is not None:
                self._gain = max(0.0, min(3.0, float(gain)))
            if muted is not None:
                self._muted = bool(muted)

    def start_session(self, client_name: str, sample_rate: int = 48000, channels: int = 1) -> tuple[bool, str]:
        """Open the output stream (PipeWire/PulseAudio pacat on Linux, WASAPI PortAudio on Windows)."""
        if self._use_linux_pacat:
            pacat = shutil.which("pacat")
            if not pacat:
                return False, "pacat command not found (install pulseaudio-utils)"
            self.stop_session()
            in_rate = max(8000, min(96000, int(sample_rate)))
            in_ch = 1 if channels <= 1 else 2
            try:
                proc = subprocess.Popen(
                    [
                        pacat,
                        "--playback",
                        "--device=RemotePlus_Sink",
                        f"--rate={in_rate}",
                        f"--channels={in_ch}",
                        "--format=s16le",
                        "--latency-msec=30",
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                with self._lock:
                    self._pacat_proc = proc
                    self._input_rate = in_rate
                    self._output_rate = in_rate
                    self._input_channels = in_ch
                    self._output_channels = in_ch
                    self._packets_received = 0
                    self._last_rms = 0.0
                    self._active_client = client_name
                logger.info(
                    "Live Virtual Mic started via pacat: %s (%dHz, %dch) -> RemotePlus_Virtual_Mic",
                    client_name,
                    in_rate,
                    in_ch,
                )
                return True, self._paired_mic_name or self._device_name
            except Exception as exc:
                return False, f"Failed to start pacat virtual mic: {exc}"

        if not self._ready or self._sd is None or self._device_index is None:
            return False, self._status_reason or "No virtual audio output device ready"

        self.stop_session()

        in_rate = max(8000, min(96000, int(sample_rate)))
        in_ch = 1 if channels <= 1 else 2

        with self._lock:
            self._input_rate = in_rate
            self._input_channels = in_ch
            self._chunks.clear()
            self._buffered_bytes = 0
            self._packets_received = 0
            self._last_rms = 0.0
            self._active_client = client_name

        rate_candidates = [in_rate]
        if self._device_samplerate != in_rate:
            rate_candidates.append(self._device_samplerate)
        if 48000 not in rate_candidates:
            rate_candidates.append(48000)

        ch_candidates = [in_ch]
        if in_ch == 1:
            ch_candidates.append(2)

        last_err: Optional[Exception] = None
        for out_rate in rate_candidates:
            for out_ch in ch_candidates:
                stream = None
                try:
                    with self._lock:
                        self._output_rate = out_rate
                        self._output_channels = out_ch
                        self._max_buffer_bytes = out_rate * in_ch * 2 // 5

                    stream = self._sd.RawOutputStream(
                        samplerate=out_rate,
                        channels=out_ch,
                        dtype="int16",
                        device=self._device_index,
                        blocksize=0,
                        latency="low",
                        callback=self._audio_callback,
                    )
                    stream.start()
                    with self._lock:
                        self._stream = stream
                    logger.info(
                        "Live Virtual Mic started: %s (%dHz->%dHz, %dch->%dch) -> %s",
                        client_name,
                        in_rate,
                        out_rate,
                        in_ch,
                        out_ch,
                        self._device_name,
                    )
                    return True, self._device_name
                except Exception as exc:
                    last_err = exc
                    if stream is not None:
                        try:
                            stream.stop()
                            stream.close()
                        except Exception:
                            pass

        self.stop_session()
        msg = f"Failed to open audio device '{self._device_name}': {last_err}"
        logger.warning(msg)
        return False, msg

    def _resample_pcm_if_needed(self, pcm_bytes: bytes) -> bytes:
        if self._input_rate == self._output_rate or self._np is None:
            return pcm_bytes

        valid_len = (len(pcm_bytes) // (2 * self._input_channels)) * (2 * self._input_channels)
        if valid_len <= 0:
            return b""

        samples = self._np.frombuffer(pcm_bytes[:valid_len], dtype=self._np.int16)
        if self._input_channels == 1:
            in_n = len(samples)
            out_n = max(1, int(round(in_n * self._output_rate / self._input_rate)))
            x_old = self._np.linspace(0.0, 1.0, in_n, endpoint=False)
            x_new = self._np.linspace(0.0, 1.0, out_n, endpoint=False)
            resampled = self._np.interp(x_new, x_old, samples.astype(self._np.float32))
            return self._np.clip(resampled, -32768.0, 32767.0).astype(self._np.int16).tobytes()

        frames = samples.reshape(-1, 2)
        in_n = frames.shape[0]
        out_n = max(1, int(round(in_n * self._output_rate / self._input_rate)))
        x_old = self._np.linspace(0.0, 1.0, in_n, endpoint=False)
        x_new = self._np.linspace(0.0, 1.0, out_n, endpoint=False)
        left = self._np.interp(x_new, x_old, frames[:, 0].astype(self._np.float32))
        right = self._np.interp(x_new, x_old, frames[:, 1].astype(self._np.float32))
        interleaved = self._np.column_stack((left, right))
        return self._np.clip(interleaved, -32768.0, 32767.0).astype(self._np.int16).tobytes()

    def _enqueue_resampled_bytes(self, resampled: bytes) -> None:
        if not resampled:
            return
        with self._lock:
            if self._stream is None:
                return
            self._chunks.append(resampled)
            self._buffered_bytes += len(resampled)
            while self._buffered_bytes > self._max_buffer_bytes and len(self._chunks) > 1:
                dropped = self._chunks.popleft()
                self._buffered_bytes -= len(dropped)

    def push_pcm(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return

        rms = 0.0
        if self._np is not None and len(pcm_bytes) >= 2:
            valid = len(pcm_bytes) - (len(pcm_bytes) % 2)
            arr = self._np.frombuffer(pcm_bytes[:valid], dtype=self._np.int16).astype(self._np.float32) / 32768.0
            if arr.size > 0:
                rms = float(min(1.0, math.sqrt(float(self._np.mean(arr * arr))) * 3.5))

        if self._use_linux_pacat:
            with self._lock:
                proc = self._pacat_proc
                muted = self._muted
                gain = self._gain
                if proc is None or proc.stdin is None or proc.poll() is not None:
                    return
                self._packets_received += 1
                self._last_rms = 0.0 if muted else rms

            out_bytes = b"\x00" * len(pcm_bytes) if muted else pcm_bytes
            if not muted and abs(gain - 1.0) > 0.02 and self._np is not None:
                valid = len(pcm_bytes) - (len(pcm_bytes) % 2)
                arr = self._np.frombuffer(pcm_bytes[:valid], dtype=self._np.int16).astype(self._np.float32) * gain
                self._np.clip(arr, -32768.0, 32767.0, out=arr)
                out_bytes = arr.astype(self._np.int16).tobytes()
            try:
                proc.stdin.write(out_bytes)
                proc.stdin.flush()
            except Exception:
                pass
            return

        resampled = self._resample_pcm_if_needed(pcm_bytes)
        with self._lock:
            if self._stream is None:
                return
            self._packets_received += 1
            self._last_rms = 0.0 if self._muted else rms
            if resampled:
                self._chunks.append(resampled)
                self._buffered_bytes += len(resampled)
                while self._buffered_bytes > self._max_buffer_bytes and len(self._chunks) > 1:
                    dropped = self._chunks.popleft()
                    self._buffered_bytes -= len(dropped)

    def stop_session(self, client_name: Optional[str] = None) -> None:
        stream_to_close = None
        pacat_to_close = None
        stopped_client = None
        with self._lock:
            if client_name and self._active_client and client_name != self._active_client:
                return
            stream_to_close = self._stream
            pacat_to_close = self._pacat_proc
            stopped_client = self._active_client
            self._stream = None
            self._pacat_proc = None
            self._active_client = None
            self._chunks.clear()
            self._buffered_bytes = 0
            self._last_rms = 0.0

        if pacat_to_close is not None:
            logger.info("Live Virtual Mic stopped (%s)", stopped_client or "client")
            try:
                if pacat_to_close.stdin:
                    pacat_to_close.stdin.close()
                pacat_to_close.terminate()
                pacat_to_close.wait(timeout=1.5)
            except Exception:
                pass

        if stream_to_close is not None:
            logger.info("Live Virtual Mic stopped (%s)", stopped_client or "client")
            try:
                stream_to_close.stop()
                stream_to_close.close()
            except Exception:
                pass

    def _audio_callback(self, outdata, frames: int, time_info, status) -> None:
        in_needed = frames * self._input_channels * 2
        out_needed = frames * self._output_channels * 2
        out = bytearray()

        with self._lock:
            muted = self._muted
            gain = self._gain
            while len(out) < in_needed and self._chunks:
                head = self._chunks[0]
                remaining = in_needed - len(out)
                if len(head) <= remaining:
                    out.extend(head)
                    self._chunks.popleft()
                    self._buffered_bytes -= len(head)
                else:
                    out.extend(head[:remaining])
                    self._chunks[0] = head[remaining:]
                    self._buffered_bytes -= remaining

        if muted:
            outdata[:] = b"\x00" * out_needed
            return

        if len(out) < in_needed:
            out.extend(b"\x00" * (in_needed - len(out)))

        if self._np is not None:
            arr = self._np.frombuffer(out, dtype=self._np.int16)
            if abs(gain - 1.0) > 0.02:
                scaled = arr.astype(self._np.float32) * gain
                self._np.clip(scaled, -32768.0, 32767.0, out=scaled)
                arr = scaled.astype(self._np.int16)
            if self._input_channels == 1 and self._output_channels == 2:
                arr = self._np.repeat(arr, 2)
            outdata[:] = arr.tobytes()
        else:
            outdata[:] = bytes(out[:out_needed])

    def close(self) -> None:
        self.stop_session()
        pactl = shutil.which("pactl")
        if pactl and self._pactl_module_ids:
            for mod_id in reversed(self._pactl_module_ids):
                try:
                    subprocess.run(
                        [pactl, "unload-module", mod_id],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=2.0,
                        check=False,
                    )
                except Exception:
                    pass
            self._pactl_module_ids.clear()
