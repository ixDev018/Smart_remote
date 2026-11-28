"""
Native Windows/Host Hardware Bridge Client for RemotePlus.exe.

Connects locally to the Docker container's `/ws/bridge/control` and `/ws/bridge/audio`
endpoints over `127.0.0.1:8765` and executes real host OS hardware actions:
  - Virtual mouse & keyboard injection (`pynput` / Win32 SendInput)
  - Verified Live Wireless Microphone WASAPI playback (`sounddevice` + `numpy`)
  - Desktop URL launching (`os.startfile`)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import threading
import time
import webbrowser
from typing import Any, Callable, Optional
from urllib.parse import quote

import websockets

from audio_receiver import AudioReceiver
from input_controller import InputController, detect_session_type

logger = logging.getLogger("remoteplus.host_bridge")


def open_url_locally(url: str) -> tuple[bool, str]:
    try:
        if platform.system() == "Windows" and hasattr(os, "startfile"):
            os.startfile(url)  # type: ignore[attr-defined]
            return True, url
        opened = webbrowser.open(url, new=2)
        return (True, url) if opened else (False, "Default browser did not open URL")
    except Exception as exc:
        return False, str(exc)


class HostBridgeClient:
    """Runs persistent control + audio bridge loops against the local Docker server."""

    def __init__(
        self,
        server_host: str,
        server_port: int,
        token: str,
        input_controller: InputController,
        audio_receiver: AudioReceiver,
        on_connection_changed: Optional[Callable[[bool], None]] = None,
    ) -> None:
        self._server_host = server_host
        self._server_port = server_port
        self._token = token
        self._input = input_controller
        self._audio = audio_receiver
        self._on_connection_changed = on_connection_changed

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._connected: bool = False

    @property
    def is_connected(self) -> bool:
        return self._connected

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_thread,
            name="RemotePlus-HostBridge",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._cancel_all_tasks, loop)
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        self._audio.stop_session()

    @staticmethod
    def _cancel_all_tasks(loop: asyncio.AbstractEventLoop) -> None:
        for task in asyncio.all_tasks(loop):
            task.cancel()

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._run_both_loops())
        except asyncio.CancelledError:
            pass
        finally:
            try:
                loop.close()
            except Exception:
                pass
            self._loop = None

    async def _run_both_loops(self) -> None:
        await asyncio.gather(
            self._control_loop(),
            self._audio_loop(),
            return_exceptions=True,
        )

    def _build_host_state_payload(self, msg_type: str = "bridge_hello") -> dict[str, Any]:
        return {
            "type": msg_type,
            "os": platform.system(),
            "session_type": detect_session_type(),
            "input_backend": f"{self._input.backend_name} (RemotePlus.exe Bridge)",
            "mic_ready": self._audio.is_ready,
            "mic_device": self._audio.device_name,
            "mic_device_index": self._audio.device_index,
            "mic_paired_input": self._audio.paired_mic_name,
            "mic_verified": self._audio.mic_verified,
            "mic_reason": self._audio.status_reason,
        }

    async def _control_loop(self) -> None:
        url = f"ws://{self._server_host}:{self._server_port}/ws/bridge/control?token={quote(self._token)}"
        while not self._stop_event.is_set():
            try:
                async with websockets.connect(url, ping_interval=15, ping_timeout=10) as ws:
                    self._set_connected(True)
                    logger.info("Connected to Docker bridge control channel")
                    await ws.send(json.dumps(self._build_host_state_payload("bridge_hello")))

                    async for raw in ws:
                        if self._stop_event.is_set():
                            break
                        if not isinstance(raw, str):
                            continue
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(msg, dict):
                            continue
                        await self._dispatch_control(ws, msg)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._set_connected(False)
                if not self._stop_event.is_set():
                    logger.debug("Bridge control reconnect pending: %s", exc)
                    await asyncio.sleep(1.2)
        self._set_connected(False)

    async def _dispatch_control(self, ws, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")

        if mtype == "move":
            self._input.move_mouse(float(msg.get("dx", 0.0)), float(msg.get("dy", 0.0)))
        elif mtype == "click":
            self._input.click_mouse(str(msg.get("button", "left")))
        elif mtype == "mouse_down":
            self._input.mouse_down(str(msg.get("button", "left")))
        elif mtype == "mouse_up":
            self._input.mouse_up(str(msg.get("button", "left")))
        elif mtype == "scroll":
            self._input.scroll(dy=float(msg.get("dy", 0.0)), dx=float(msg.get("dx", 0.0)))
        elif mtype == "key":
            code = str(msg.get("code", "")).strip()
            if code:
                self._input.press_key(code)
        elif mtype == "hotkey":
            keys = msg.get("keys")
            if isinstance(keys, list):
                self._input.press_hotkey([str(k) for k in keys])
        elif mtype == "text":
            val = str(msg.get("value", ""))
            if val:
                self._input.type_text(val)
        elif mtype == "mic_control":
            self._audio.set_controls(
                gain=float(msg["gain"]) if msg.get("gain") is not None else None,
                muted=bool(msg["muted"]) if msg.get("muted") is not None else None,
            )
        elif mtype == "rpc":
            asyncio.create_task(self._handle_rpc(ws, msg))

    async def _handle_rpc(self, ws, msg: dict[str, Any]) -> None:
        req_id = str(msg.get("req_id", ""))
        action = str(msg.get("action", ""))
        ok = False
        data: dict[str, Any] = {}
        error = ""

        try:
            if action == "launch_url":
                url = str(msg.get("url", ""))
                ok, detail = await asyncio.to_thread(open_url_locally, url)
                if ok:
                    data = {"url": detail}
                else:
                    error = detail

            elif action == "list_audio_devices":
                devices = await asyncio.to_thread(self._audio.list_clean_output_devices)
                ok = True
                data = {
                    "selected_index": self._audio.device_index,
                    "selected_name": self._audio.device_name,
                    "paired_mic": self._audio.paired_mic_name,
                    "verified": self._audio.mic_verified,
                    "ready": self._audio.is_ready,
                    "streaming": self._audio.is_streaming,
                    "devices": [
                        {
                            "index": d.index,
                            "name": d.name,
                            "hostapi": d.hostapi,
                            "samplerate": d.default_samplerate,
                            "is_virtual": d.is_virtual,
                            "paired_mic": d.paired_input_name,
                            "verified": d.loopback_verified,
                        }
                        for d in devices
                    ],
                }

            elif action == "select_audio_device":
                selector = msg.get("device")
                ok, detail = await asyncio.to_thread(self._audio.set_output_device, selector)
                if ok:
                    data = self._build_host_state_payload("mic_state")
                else:
                    error = detail

            elif action == "verify_audio":
                ok, message = await asyncio.to_thread(self._audio.verify_current_device)
                data = {
                    **self._build_host_state_payload("mic_state"),
                    "verified": ok,
                    "message": message,
                }
                if not ok:
                    error = message

            elif action == "play_test_tone":
                ok, message = await asyncio.to_thread(self._audio.play_test_tone)
                if ok:
                    data = {"message": message}
                else:
                    error = message
            else:
                error = f"Unknown RPC action: {action}"
        except Exception as exc:
            ok = False
            error = str(exc)

        try:
            await ws.send(
                json.dumps(
                    {
                        "type": "rpc_result",
                        "req_id": req_id,
                        "ok": ok,
                        "data": data,
                        "error": error,
                    }
                )
            )
        except Exception:
            pass

    async def _audio_loop(self) -> None:
        url = f"ws://{self._server_host}:{self._server_port}/ws/bridge/audio?token={quote(self._token)}"
        while not self._stop_event.is_set():
            try:
                async with websockets.connect(url, ping_interval=15, ping_timeout=10, max_size=2**20) as ws:
                    logger.info("Connected to Docker bridge audio channel")
                    last_stats = time.monotonic()

                    async for packet in ws:
                        if self._stop_event.is_set():
                            break
                        if isinstance(packet, (bytes, bytearray)):
                            self._audio.push_pcm(bytes(packet))
                            now = time.monotonic()
                            if now - last_stats >= 0.14:
                                last_stats = now
                                try:
                                    await ws.send(
                                        json.dumps({"type": "audio_stats", **self._audio.get_stream_stats()})
                                    )
                                except Exception:
                                    pass
                        elif isinstance(packet, str):
                            try:
                                msg = json.loads(packet)
                            except json.JSONDecodeError:
                                continue
                            mtype = msg.get("type")
                            if mtype == "audio_start":
                                ok, detail = await asyncio.to_thread(
                                    self._audio.start_session,
                                    str(msg.get("client", "Remote Mic")),
                                    int(msg.get("rate", 48000)),
                                    int(msg.get("channels", 1)),
                                )
                                await ws.send(
                                    json.dumps(
                                        {
                                            "type": "audio_ready",
                                            "ok": ok,
                                            "device": detail if ok else "",
                                            "error": "" if ok else detail,
                                        }
                                    )
                                )
                            elif mtype == "audio_stop":
                                await asyncio.to_thread(
                                    self._audio.stop_session,
                                    str(msg.get("client", "")) or None,
                                )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._audio.stop_session()
                if not self._stop_event.is_set():
                    logger.debug("Bridge audio reconnect pending: %s", exc)
                    await asyncio.sleep(1.2)
        self._audio.stop_session()

    def _set_connected(self, value: bool) -> None:
        if self._connected != value:
            self._connected = value
            if self._on_connection_changed is not None:
                try:
                    self._on_connection_changed(value)
                except Exception:
                    pass
