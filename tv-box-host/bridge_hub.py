"""
Docker-to-Host Hardware Bridge Hub for RemotePlus (Option 3 Hybrid Architecture).

When `tv-box-host` runs inside a Docker container on Windows 11, Docker's Linux VM
cannot directly inject Win32 mouse/keyboard events, open Windows WASAPI virtual mic
devices, or launch Windows desktop browsers.

`BridgeHub` exposes two token-authenticated internal WebSocket endpoints:
  - `WS /ws/bridge/control?token=...` — forwards input commands (move, click, key,
    hotkey, text, scroll) and RPCs (launch URL, list/select/verify/test audio devices)
    to the native `RemotePlus.exe` host bridge running on Windows.
  - `WS /ws/bridge/audio?token=...`   — relays binary PCM microphone frames from
    connected phones directly to `RemotePlus.exe`'s native WASAPI AudioReceiver.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any, Optional

from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger("remoteplus.bridge_hub")


class BridgeHub:
    """Coordinates bidirectional control, RPC, and binary audio relay with RemotePlus.exe."""

    def __init__(self, expected_token: str) -> None:
        self._expected_token = expected_token.strip()

        # Control channel state
        self._control_ws: Optional[WebSocket] = None
        self._control_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=512)
        self._pending_rpcs: dict[str, asyncio.Future[dict[str, Any]]] = {}

        # Audio channel state
        self._audio_ws: Optional[WebSocket] = None
        self._audio_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=256)
        self._audio_start_future: Optional[asyncio.Future[dict[str, Any]]] = None
        self._active_phone_audio_ws: Optional[WebSocket] = None
        self._audio_streaming: bool = False

        # Host hardware snapshot reported by RemotePlus.exe on connect
        self.host_state: dict[str, Any] = {
            "os": "Host Bridge",
            "session_type": "bridge",
            "input_backend": "Waiting for RemotePlus.exe bridge…",
            "mic_ready": False,
            "mic_device": "",
            "mic_device_index": None,
            "mic_paired_input": "",
            "mic_verified": False,
            "mic_reason": "Waiting for RemotePlus.exe desktop bridge to connect…",
        }
        self._on_status_changed = None

    def set_status_callback(self, callback) -> None:
        self._on_status_changed = callback

    @property
    def control_connected(self) -> bool:
        return self._control_ws is not None

    @property
    def audio_connected(self) -> bool:
        return self._audio_ws is not None

    @property
    def is_streaming_audio(self) -> bool:
        return self._audio_streaming

    def validate_token(self, token: str) -> bool:
        if not self._expected_token:
            return True
        return token == self._expected_token

    def enqueue_control(self, payload: dict[str, Any]) -> bool:
        """Non-blocking enqueue of an input/control command for the host bridge."""
        if self._control_ws is None:
            return False
        try:
            self._control_queue.put_nowait(payload)
            return True
        except asyncio.QueueFull:
            # Drop oldest motion event under extreme burst to preserve low latency
            try:
                self._control_queue.get_nowait()
                self._control_queue.put_nowait(payload)
                return True
            except Exception:
                return False

    async def call_rpc(
        self,
        action: str,
        params: Optional[dict[str, Any]] = None,
        timeout: float = 6.0,
    ) -> dict[str, Any]:
        """Execute a request/response RPC against RemotePlus.exe over `/ws/bridge/control`."""
        if self._control_ws is None:
            return {"ok": False, "error": "RemotePlus.exe desktop bridge is not connected yet"}

        req_id = uuid.uuid4().hex[:12]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_rpcs[req_id] = fut

        msg = {"type": "rpc", "req_id": req_id, "action": action, **(params or {})}
        if not self.enqueue_control(msg):
            self._pending_rpcs.pop(req_id, None)
            return {"ok": False, "error": "Bridge control queue unavailable"}

        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            return {"ok": False, "error": f"Desktop bridge timed out on '{action}'"}
        finally:
            self._pending_rpcs.pop(req_id, None)

    async def start_audio_relay(
        self,
        phone_ws: WebSocket,
        client_name: str,
        sample_rate: int,
        channels: int,
    ) -> tuple[bool, str]:
        if self._audio_ws is None:
            return False, "RemotePlus.exe audio bridge is not connected"

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._audio_start_future = fut
        self._active_phone_audio_ws = phone_ws

        self._clear_audio_queue()
        await self._audio_queue.put(
            (
                "json",
                {
                    "type": "audio_start",
                    "client": client_name,
                    "rate": sample_rate,
                    "channels": channels,
                },
            )
        )

        try:
            res = await asyncio.wait_for(fut, timeout=5.0)
        except asyncio.TimeoutError:
            self._audio_start_future = None
            self._active_phone_audio_ws = None
            return False, "Desktop audio bridge timed out opening virtual mic"
        finally:
            self._audio_start_future = None

        if res.get("ok"):
            self._audio_streaming = True
            return True, str(res.get("device", self.host_state.get("mic_device", "PC Mic")))
        self._active_phone_audio_ws = None
        return False, str(res.get("error", "Desktop virtual mic unavailable"))

    def forward_audio_pcm(self, pcm_bytes: bytes) -> None:
        if self._audio_ws is None or not pcm_bytes:
            return
        try:
            self._audio_queue.put_nowait(("bytes", pcm_bytes))
        except asyncio.QueueFull:
            try:
                self._audio_queue.get_nowait()
                self._audio_queue.put_nowait(("bytes", pcm_bytes))
            except Exception:
                pass

    async def stop_audio_relay(self, client_name: str) -> None:
        self._audio_streaming = False
        self._active_phone_audio_ws = None
        if self._audio_ws is not None:
            try:
                await self._audio_queue.put(("json", {"type": "audio_stop", "client": client_name}))
            except Exception:
                pass

    def _clear_audio_queue(self) -> None:
        while not self._audio_queue.empty():
            try:
                self._audio_queue.get_nowait()
            except Exception:
                break

    async def handle_control_ws(self, ws: WebSocket) -> None:
        """Serve the persistent `/ws/bridge/control` connection from RemotePlus.exe."""
        await ws.accept()
        self._control_ws = ws
        logger.info("Desktop bridge connected (/ws/bridge/control)")

        async def sender() -> None:
            while True:
                msg = await self._control_queue.get()
                await ws.send_json(msg)

        sender_task = asyncio.create_task(sender())
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(data, dict):
                    continue

                msg_type = data.get("type")
                if msg_type == "bridge_hello":
                    self._apply_host_state(data)
                    if callable(self._on_status_changed):
                        await self._on_status_changed()
                elif msg_type == "mic_state":
                    self._apply_host_state(data)
                    if callable(self._on_status_changed):
                        await self._on_status_changed()
                elif msg_type == "rpc_result":
                    req_id = str(data.get("req_id", ""))
                    fut = self._pending_rpcs.get(req_id)
                    if fut is not None and not fut.done():
                        fut.set_result(data)
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.debug("Bridge control WS ended: %s", exc)
        finally:
            sender_task.cancel()
            if self._control_ws is ws:
                self._control_ws = None
                self.host_state["input_backend"] = "Desktop bridge disconnected"
                self.host_state["mic_ready"] = False
            for fut in list(self._pending_rpcs.values()):
                if not fut.done():
                    fut.set_result({"ok": False, "error": "Desktop bridge disconnected"})
            self._pending_rpcs.clear()
            logger.info("Desktop bridge disconnected (/ws/bridge/control)")

    async def handle_audio_ws(self, ws: WebSocket) -> None:
        """Serve the persistent `/ws/bridge/audio` connection from RemotePlus.exe."""
        await ws.accept()
        self._audio_ws = ws
        logger.info("Desktop audio bridge connected (/ws/bridge/audio)")

        async def sender() -> None:
            while True:
                kind, payload = await self._audio_queue.get()
                if kind == "bytes":
                    await ws.send_bytes(payload)
                else:
                    await ws.send_json(payload)

        sender_task = asyncio.create_task(sender())
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(data, dict):
                    continue

                msg_type = data.get("type")
                if msg_type == "audio_ready":
                    if self._audio_start_future is not None and not self._audio_start_future.done():
                        self._audio_start_future.set_result(data)
                elif msg_type == "audio_stats":
                    phone_ws = self._active_phone_audio_ws
                    if phone_ws is not None:
                        try:
                            await phone_ws.send_json({"type": "stats", **data})
                        except Exception:
                            pass
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.debug("Bridge audio WS ended: %s", exc)
        finally:
            sender_task.cancel()
            if self._audio_ws is ws:
                self._audio_ws = None
                self._audio_streaming = False
            if self._audio_start_future is not None and not self._audio_start_future.done():
                self._audio_start_future.set_result({"ok": False, "error": "Audio bridge disconnected"})
            logger.info("Desktop audio bridge disconnected (/ws/bridge/audio)")

    def _apply_host_state(self, data: dict[str, Any]) -> None:
        for key in (
            "os",
            "session_type",
            "input_backend",
            "mic_ready",
            "mic_device",
            "mic_device_index",
            "mic_paired_input",
            "mic_verified",
            "mic_reason",
        ):
            if key in data:
                self.host_state[key] = data[key]


class BridgeInputController:
    """Drop-in InputController replacement that forwards every input command to BridgeHub."""

    def __init__(self, hub: BridgeHub) -> None:
        self._hub = hub

    @property
    def backend_name(self) -> str:
        return str(self._hub.host_state.get("input_backend", "Docker -> Host Bridge"))

    def press_key(self, code: str) -> None:
        self._hub.enqueue_control({"type": "key", "code": code})

    def press_hotkey(self, keys: list[str]) -> None:
        self._hub.enqueue_control({"type": "hotkey", "keys": list(keys)})

    def type_text(self, value: str) -> None:
        self._hub.enqueue_control({"type": "text", "value": value})

    def move_mouse(self, dx: float, dy: float) -> None:
        self._hub.enqueue_control({"type": "move", "dx": dx, "dy": dy})

    def click_mouse(self, button: str = "left") -> None:
        self._hub.enqueue_control({"type": "click", "button": button})

    def mouse_down(self, button: str = "left") -> None:
        self._hub.enqueue_control({"type": "mouse_down", "button": button})

    def mouse_up(self, button: str = "left") -> None:
        self._hub.enqueue_control({"type": "mouse_up", "button": button})

    def scroll(self, dy: float, dx: float = 0.0) -> None:
        self._hub.enqueue_control({"type": "scroll", "dy": dy, "dx": dx})

    def close(self) -> None:
        pass


class BridgeAudioProxy:
    """Drop-in AudioReceiver status proxy backed by RemotePlus.exe via BridgeHub."""

    def __init__(self, hub: BridgeHub) -> None:
        self._hub = hub

    @property
    def is_ready(self) -> bool:
        return bool(self._hub.host_state.get("mic_ready", False))

    @property
    def device_index(self) -> Optional[int]:
        return self._hub.host_state.get("mic_device_index")

    @property
    def device_name(self) -> str:
        return str(self._hub.host_state.get("mic_device", ""))

    @property
    def paired_mic_name(self) -> str:
        return str(self._hub.host_state.get("mic_paired_input", ""))

    @property
    def mic_verified(self) -> bool:
        return bool(self._hub.host_state.get("mic_verified", False))

    @property
    def status_reason(self) -> str:
        return str(self._hub.host_state.get("mic_reason", ""))

    @property
    def is_streaming(self) -> bool:
        return self._hub.is_streaming_audio

    def set_controls(self, gain: Optional[float] = None, muted: Optional[bool] = None) -> None:
        self._hub.enqueue_control({"type": "mic_control", "gain": gain, "muted": muted})

    def close(self) -> None:
        pass
