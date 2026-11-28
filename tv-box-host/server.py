"""
FastAPI HTTP + WebSocket server for RemotePlus.

Endpoints:
  - GET  /                   -> Mobile-first PWA Remote UI (`web_remote/index.html`)
  - GET  /manifest.json, ... -> PWA assets (`web_remote/`)
  - GET  /api/info           -> Host identity, OS, session type, virtual mic status, connected count
  - GET  /api/clients        -> Currently connected Wi-Fi remote devices
  - GET  /api/apps           -> Configured launcher apps from `apps.json`
  - WS   /ws                 -> Real-time bidirectional control channel (JSON schema)
  - WS   /ws/audio           -> Live Virtual Microphone PCM stream (raw binary int16 frames)
"""

from __future__ import annotations

import io
import json
import logging
import os
import platform
import re
import time
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from audio_receiver import AudioReceiver
from bridge_hub import BridgeHub
from input_controller import InputController, detect_session_type

logger = logging.getLogger("remoteplus.server")

DEFAULT_APPS = [
    {
        "name": "YouTube",
        "url": "https://www.youtube.com",
        "user_agent": "",
    },
    {
        "name": "Custom Stream",
        "url": "https://example.com",
        "user_agent": "",
    },
]


class QuickLaunchAppPayload(BaseModel):
    name: str
    url: str
    user_agent: str = ""


class QuickLaunchAppsReplacePayload(BaseModel):
    items: list[QuickLaunchAppPayload]


class AudioDeviceSelectPayload(BaseModel):
    device: int | str


class LaunchUrlPayload(BaseModel):
    url: str


def open_url_on_host(url: str) -> tuple[bool, str]:
    """Open an HTTP(S) URL in the PC's default desktop browser reliably across Windows & Linux."""
    try:
        if platform.system() == "Windows" and hasattr(os, "startfile"):
            os.startfile(url)  # type: ignore[attr-defined]
            return True, url
        opened = webbrowser.open(url, new=2)
        if not opened:
            return False, "System default browser did not accept URL"
        return True, url
    except Exception as exc:
        logger.warning("Could not open browser for %s: %s", url, exc)
        return False, str(exc)


def normalize_app_entry(name: str, url: str, user_agent: str = "") -> dict[str, str]:
    """Validate and normalize a quick launch app's display name and HTTP(S) URL."""
    clean_name = name.strip()
    clean_url = url.strip()
    if not clean_name:
        raise ValueError("App name cannot be empty")
    if not clean_url:
        raise ValueError("App link cannot be empty")
    if any(ch.isspace() for ch in clean_url):
        raise ValueError("App link cannot contain spaces")

    # Distinguish explicit URI schemes (http://, https://, javascript:, file:) from host:port
    has_scheme_prefix = bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", clean_url))
    is_host_port = bool(re.match(r"^[a-zA-Z0-9.-]+:\d+(/|$)", clean_url))

    if not has_scheme_prefix or is_host_port:
        clean_url = f"https://{clean_url}"

    parsed = urlparse(clean_url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("App link must be a valid http:// or https:// URL")

    return {
        "name": clean_name[:60],
        "url": clean_url[:2048],
        "user_agent": user_agent.strip(),
    }


def save_apps(apps_path: Path, items: list[dict[str, str]]) -> None:
    """Persist quick launch app tiles cleanly to `apps.json`."""
    apps_path.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")


def load_or_create_apps(apps_path: Path) -> list[dict[str, str]]:
    """Read `apps.json`, creating it with defaults only if the file does not exist yet."""
    if not apps_path.exists():
        defaults = [dict(a) for a in DEFAULT_APPS]
        save_apps(apps_path, defaults)
        return defaults
    try:
        raw = json.loads(apps_path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [
                {
                    "name": str(item.get("name", "App")),
                    "url": str(item.get("url", "")),
                    "user_agent": str(item.get("user_agent", "")),
                }
                for item in raw
                if isinstance(item, dict) and item.get("url")
            ]
    except Exception as exc:
        logger.warning("Failed to parse %s (%s); using defaults", apps_path, exc)
    return [dict(a) for a in DEFAULT_APPS]


@dataclass
class ConnectedClient:
    client_id: str
    name: str
    platform: str
    ip: str
    connected_at: float = field(default_factory=time.time)
    mic_active: bool = False


@dataclass
class HostConfig:
    host_id: str
    name: str
    ip: str
    port: int = 8765
    https_port: Optional[int] = None
    mode: str = "headless"
    version: str = "1.0.0"
    apps_path: Path = Path("apps.json")
    web_remote_dir: Path = Path("web_remote")
    os_name_override: Optional[str] = None
    session_type_override: Optional[str] = None


def create_app(
    config: HostConfig,
    input_controller: InputController,
    audio_receiver: AudioReceiver,
    on_launch_url: Optional[Callable[[str], None]] = None,
    bridge_hub: Optional[BridgeHub] = None,
) -> FastAPI:
    """Build the FastAPI app with cleanly injected input, audio, launcher, and optional Docker bridge hooks."""
    app = FastAPI(title="RemotePlus Host", version=config.version)
    clients: dict[str, ConnectedClient] = {}
    active_sockets: set[WebSocket] = set()
    client_seq = 0
    web_dir = config.web_remote_dir.resolve()
    os_name = config.os_name_override or platform.system()
    session_type = config.session_type_override or detect_session_type()

    # Ensure apps.json exists on startup
    load_or_create_apps(config.apps_path)

    def public_apps_list(items: list[dict[str, str]]) -> list[dict[str, str]]:
        return [{"name": a["name"], "url": a["url"]} for a in items]

    async def broadcast_apps(items: list[dict[str, str]]) -> None:
        payload = {"type": "apps", "items": public_apps_list(items)}
        stale: list[WebSocket] = []
        for sock in list(active_sockets):
            try:
                await sock.send_json(payload)
            except Exception:
                stale.append(sock)
        for sock in stale:
            active_sockets.discard(sock)

    async def broadcast_mic_status(error: str = "") -> None:
        payload = {
            "type": "mic_status",
            "ready": audio_receiver.is_ready,
            "active": audio_receiver.is_streaming,
            "device": audio_receiver.device_name,
            "device_index": getattr(audio_receiver, "device_index", None),
            "paired_mic": getattr(audio_receiver, "paired_mic_name", ""),
            "verified": getattr(audio_receiver, "mic_verified", False),
            "error": error,
        }
        stale: list[WebSocket] = []
        for sock in list(active_sockets):
            try:
                await sock.send_json(payload)
            except Exception:
                stale.append(sock)
        for sock in stale:
            active_sockets.discard(sock)

    def build_host_info() -> dict[str, Any]:
        eff_os = (
            str(bridge_hub.host_state.get("os") or os_name)
            if bridge_hub is not None and bridge_hub.control_connected
            else os_name
        )
        eff_session = (
            str(bridge_hub.host_state.get("session_type") or session_type)
            if bridge_hub is not None and bridge_hub.control_connected
            else session_type
        )
        return {
            "id": config.host_id,
            "name": config.name,
            "ip": config.ip,
            "port": config.port,
            "https_port": config.https_port,
            "https_url": f"https://{config.ip}:{config.https_port}" if config.https_port else None,
            "os": eff_os,
            "session_type": eff_session,
            "input_backend": input_controller.backend_name,
            "bridge_mode": bridge_hub is not None,
            "bridge_connected": bridge_hub.control_connected if bridge_hub is not None else False,
            "mic_ready": audio_receiver.is_ready,
            "mic_device": audio_receiver.device_name,
            "mic_device_index": getattr(audio_receiver, "device_index", None),
            "mic_paired_input": getattr(audio_receiver, "paired_mic_name", ""),
            "mic_verified": getattr(audio_receiver, "mic_verified", False),
            "mic_streaming": audio_receiver.is_streaming,
            "mic_reason": audio_receiver.status_reason,
            "mode": config.mode,
            "version": config.version,
            "connected_clients": len(clients),
        }

    if bridge_hub is not None:
        bridge_hub.set_status_callback(broadcast_mic_status)

    def serve_web_file(filename: str, media_type: Optional[str] = None):
        target = (web_dir / filename).resolve()
        if not str(target).startswith(str(web_dir)) or not target.is_file():
            return JSONResponse({"error": "Not found"}, status_code=404)
        headers = {"Cache-Control": "no-cache"}
        return FileResponse(target, media_type=media_type, headers=headers)

    @app.get("/")
    async def index():
        return serve_web_file("index.html", "text/html; charset=utf-8")

    @app.get("/setup")
    async def setup_wizard():
        return serve_web_file("setup.html", "text/html; charset=utf-8")

    @app.get("/api/qr.svg")
    async def api_qr_svg(mode: str = Query(default="auto")):
        use_https = (mode == "https") or (mode == "auto" and bool(config.https_port))
        if use_https and config.https_port:
            target_url = f"https://{config.ip}:{config.https_port}"
        else:
            target_url = f"http://{config.ip}:{config.port}"

        try:
            import qrcode  # type: ignore
            from qrcode.image.svg import SvgPathImage  # type: ignore

            qr = qrcode.QRCode(
                version=None,
                error_correction=qrcode.constants.ERROR_CORRECT_M,
                box_size=10,
                border=3,
            )
            qr.add_data(target_url)
            qr.make(fit=True)
            img = qr.make_image(image_factory=SvgPathImage)
            buf = io.BytesIO()
            img.save(buf)
            svg_text = buf.getvalue().decode("utf-8")
            # Inject a solid crisp white background rect so dark-mode screens stay 100% scannable
            svg_text = svg_text.replace(
                "<path ",
                '<rect width="100%" height="100%" fill="#ffffff"/>\n<path ',
                1,
            )
            return Response(
                content=svg_text,
                media_type="image/svg+xml",
                headers={"Cache-Control": "no-cache"},
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"QR generation failed: {exc}") from exc

    @app.get("/style.css")
    async def style_css():
        return serve_web_file("style.css", "text/css; charset=utf-8")

    @app.get("/app.js")
    async def app_js():
        return serve_web_file("app.js", "application/javascript; charset=utf-8")

    @app.get("/manifest.json")
    async def manifest_json():
        return serve_web_file("manifest.json", "application/manifest+json")

    @app.get("/sw.js")
    async def service_worker():
        return serve_web_file("sw.js", "application/javascript; charset=utf-8")

    @app.get("/mic-worklet.js")
    async def mic_worklet_js():
        return serve_web_file("mic-worklet.js", "application/javascript; charset=utf-8")

    @app.get("/icon.svg")
    async def icon_svg():
        return serve_web_file("icon.svg", "image/svg+xml")

    @app.get("/api/info")
    async def api_info():
        return build_host_info()

    @app.get("/api/clients")
    async def api_clients():
        return {
            "clients": [
                {
                    "id": c.client_id,
                    "name": c.name,
                    "platform": c.platform,
                    "ip": c.ip,
                    "connected_at": c.connected_at,
                    "mic_active": c.mic_active,
                }
                for c in clients.values()
            ]
        }

    @app.get("/api/audio/devices")
    async def api_audio_devices():
        if bridge_hub is not None:
            res = await bridge_hub.call_rpc("list_audio_devices")
            if not res.get("ok"):
                return {
                    "selected_index": audio_receiver.device_index,
                    "selected_name": audio_receiver.device_name,
                    "paired_mic": audio_receiver.paired_mic_name,
                    "verified": audio_receiver.mic_verified,
                    "ready": audio_receiver.is_ready,
                    "streaming": audio_receiver.is_streaming,
                    "devices": [],
                }
            return res.get("data", {})

        list_fn = getattr(audio_receiver, "list_clean_output_devices", None)
        devices = list_fn() if callable(list_fn) else []
        return {
            "selected_index": getattr(audio_receiver, "device_index", None),
            "selected_name": audio_receiver.device_name,
            "paired_mic": getattr(audio_receiver, "paired_mic_name", ""),
            "verified": getattr(audio_receiver, "mic_verified", False),
            "ready": audio_receiver.is_ready,
            "streaming": audio_receiver.is_streaming,
            "devices": [
                {
                    "index": d.index,
                    "name": d.name,
                    "hostapi": d.hostapi,
                    "samplerate": d.default_samplerate,
                    "is_virtual": d.is_virtual,
                    "paired_mic": getattr(d, "paired_input_name", ""),
                    "verified": getattr(d, "loopback_verified", None),
                }
                for d in devices
            ],
        }

    @app.post("/api/audio/device")
    async def api_select_audio_device(payload: AudioDeviceSelectPayload):
        if bridge_hub is not None:
            res = await bridge_hub.call_rpc("select_audio_device", {"device": payload.device})
            if not res.get("ok"):
                raise HTTPException(status_code=400, detail=res.get("error", "Bridge device switch failed"))
            data = res.get("data", {})
            bridge_hub._apply_host_state(data)
            await broadcast_mic_status()
            return {
                "ok": True,
                "device": audio_receiver.device_name,
                "device_index": audio_receiver.device_index,
                "paired_mic": audio_receiver.paired_mic_name,
                "verified": audio_receiver.mic_verified,
                "ready": audio_receiver.is_ready,
            }

        select_fn = getattr(audio_receiver, "set_output_device", None)
        if not callable(select_fn):
            raise HTTPException(status_code=501, detail="Audio device switching unavailable")
        ok, detail = select_fn(payload.device)
        if not ok:
            raise HTTPException(status_code=400, detail=detail)
        await broadcast_mic_status()
        return {
            "ok": True,
            "device": audio_receiver.device_name,
            "device_index": getattr(audio_receiver, "device_index", None),
            "paired_mic": getattr(audio_receiver, "paired_mic_name", ""),
            "verified": getattr(audio_receiver, "mic_verified", False),
            "ready": audio_receiver.is_ready,
        }

    @app.post("/api/audio/verify")
    async def api_verify_audio_loopback():
        if bridge_hub is not None:
            res = await bridge_hub.call_rpc("verify_audio", timeout=8.0)
            data = res.get("data", {})
            if "mic_verified" in data:
                bridge_hub._apply_host_state(data)
            await broadcast_mic_status()
            return {
                "ok": bool(res.get("ok")),
                "verified": bool(data.get("verified", res.get("ok"))),
                "message": str(data.get("message") or res.get("error", "")),
                "paired_mic": audio_receiver.paired_mic_name,
            }

        verify_fn = getattr(audio_receiver, "verify_current_device", None)
        if not callable(verify_fn):
            raise HTTPException(status_code=501, detail="Audio loopback verification unavailable")
        ok, message = verify_fn()
        await broadcast_mic_status()
        return {
            "ok": ok,
            "verified": ok,
            "message": message,
            "paired_mic": getattr(audio_receiver, "paired_mic_name", ""),
        }

    @app.post("/api/audio/test-tone")
    async def api_audio_test_tone():
        if bridge_hub is not None:
            res = await bridge_hub.call_rpc("play_test_tone")
            if not res.get("ok"):
                raise HTTPException(status_code=400, detail=res.get("error", "Test tone failed"))
            return {"ok": True, "message": str(res.get("data", {}).get("message", "Played test tone"))}

        tone_fn = getattr(audio_receiver, "play_test_tone", None)
        if not callable(tone_fn):
            raise HTTPException(status_code=501, detail="Test tone unavailable")
        ok, detail = tone_fn()
        if not ok:
            raise HTTPException(status_code=400, detail=detail)
        return {"ok": True, "message": detail}

    @app.post("/api/launch")
    async def api_launch_url(payload: LaunchUrlPayload):
        try:
            url = normalize_app_entry("Launch", payload.url)["url"]
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if on_launch_url is not None:
            on_launch_url(url)
            return {"ok": True, "url": url}
        if bridge_hub is not None:
            res = await bridge_hub.call_rpc("launch_url", {"url": url})
            if not res.get("ok"):
                raise HTTPException(status_code=500, detail=res.get("error", "Desktop bridge could not launch URL"))
            return {"ok": True, "url": url}
        ok, detail = open_url_on_host(url)
        if not ok:
            raise HTTPException(status_code=500, detail=detail)
        return {"ok": True, "url": url}

    @app.get("/api/apps")
    async def api_apps():
        items = load_or_create_apps(config.apps_path)
        return {"items": public_apps_list(items)}

    @app.post("/api/apps", status_code=201)
    async def api_add_app(payload: QuickLaunchAppPayload):
        try:
            entry = normalize_app_entry(payload.name, payload.url, payload.user_agent)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        items = load_or_create_apps(config.apps_path)
        items.append(entry)
        save_apps(config.apps_path, items)
        await broadcast_apps(items)
        return {"items": public_apps_list(items)}

    @app.put("/api/apps")
    async def api_replace_apps(payload: QuickLaunchAppsReplacePayload):
        try:
            items = [
                normalize_app_entry(a.name, a.url, a.user_agent)
                for a in payload.items
            ]
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        save_apps(config.apps_path, items)
        await broadcast_apps(items)
        return {"items": public_apps_list(items)}

    @app.put("/api/apps/{index}")
    async def api_update_app(index: int, payload: QuickLaunchAppPayload):
        items = load_or_create_apps(config.apps_path)
        if index < 0 or index >= len(items):
            raise HTTPException(status_code=404, detail="Quick launch app not found")
        try:
            existing_ua = items[index].get("user_agent", "")
            entry = normalize_app_entry(
                payload.name,
                payload.url,
                payload.user_agent if payload.user_agent else existing_ua,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        items[index] = entry
        save_apps(config.apps_path, items)
        await broadcast_apps(items)
        return {"items": public_apps_list(items)}

    @app.delete("/api/apps/{index}")
    async def api_delete_app(index: int):
        items = load_or_create_apps(config.apps_path)
        if index < 0 or index >= len(items):
            raise HTTPException(status_code=404, detail="Quick launch app not found")
        items.pop(index)
        save_apps(config.apps_path, items)
        await broadcast_apps(items)
        return {"items": public_apps_list(items)}

    @app.websocket("/ws")
    async def control_ws(ws: WebSocket):
        nonlocal client_seq
        await ws.accept()
        active_sockets.add(ws)

        client_seq += 1
        cid = f"client-{client_seq}"
        peer_ip = ws.client.host if ws.client else "unknown"
        client_rec = ConnectedClient(
            client_id=cid,
            name=f"Remote ({peer_ip})",
            platform="unknown",
            ip=peer_ip,
        )
        clients[cid] = client_rec
        logger.info("Remote connected: %s [%s]", client_rec.name, peer_ip)

        try:
            # 1. Sync apps.json tiles immediately on connect (per spec)
            apps = load_or_create_apps(config.apps_path)
            await ws.send_json(
                {
                    "type": "apps",
                    "items": [{"name": a["name"], "url": a["url"]} for a in apps],
                }
            )
            # 2. Send rich host capabilities (device name, OS, virtual mic readiness)
            await ws.send_json({"type": "host_info", **build_host_info()})

            while True:
                raw_text = await ws.receive_text()
                try:
                    msg = json.loads(raw_text)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue

                msg_type = msg.get("type")

                if msg_type == "move":
                    dx = float(msg.get("dx", 0.0))
                    dy = float(msg.get("dy", 0.0))
                    input_controller.move_mouse(dx, dy)

                elif msg_type == "click":
                    button = str(msg.get("button", "left"))
                    input_controller.click_mouse(button)

                elif msg_type == "mouse_down":
                    button = str(msg.get("button", "left"))
                    input_controller.mouse_down(button)

                elif msg_type == "mouse_up":
                    button = str(msg.get("button", "left"))
                    input_controller.mouse_up(button)

                elif msg_type == "scroll":
                    dy = float(msg.get("dy", 0.0))
                    dx = float(msg.get("dx", 0.0))
                    input_controller.scroll(dy=dy, dx=dx)

                elif msg_type == "key":
                    code = str(msg.get("code", "")).strip()
                    if code:
                        input_controller.press_key(code)

                elif msg_type == "hotkey":
                    keys = msg.get("keys")
                    if isinstance(keys, list):
                        input_controller.press_hotkey([str(k) for k in keys])

                elif msg_type == "text":
                    value = str(msg.get("value", ""))
                    if value:
                        input_controller.type_text(value)

                elif msg_type == "launch":
                    raw_url = str(msg.get("url", "")).strip()
                    try:
                        url = normalize_app_entry("Launch", raw_url)["url"]
                    except ValueError as exc:
                        await ws.send_json({"type": "launch_result", "ok": False, "error": str(exc)})
                        continue
                    if on_launch_url is not None:
                        on_launch_url(url)
                        await ws.send_json({"type": "launch_result", "ok": True, "url": url})
                    elif bridge_hub is not None:
                        res = await bridge_hub.call_rpc("launch_url", {"url": url})
                        ok = bool(res.get("ok"))
                        await ws.send_json(
                            {
                                "type": "launch_result",
                                "ok": ok,
                                "url": url,
                                "error": "" if ok else str(res.get("error", "Bridge launch failed")),
                            }
                        )
                    else:
                        logger.info("Opening URL in default browser: %s", url)
                        ok, detail = open_url_on_host(url)
                        await ws.send_json(
                            {
                                "type": "launch_result",
                                "ok": ok,
                                "url": url,
                                "error": "" if ok else detail,
                            }
                        )

                elif msg_type == "hello":
                    new_name = str(msg.get("client_name", "")).strip()
                    new_plat = str(msg.get("platform", "")).strip()
                    if new_name:
                        client_rec.name = new_name
                    if new_plat:
                        client_rec.platform = new_plat
                    logger.info(
                        "Remote identified: %s (%s) at %s",
                        client_rec.name,
                        client_rec.platform,
                        client_rec.ip,
                    )

                elif msg_type == "ping":
                    await ws.send_json({"type": "pong", "ts": msg.get("ts")})

                elif msg_type == "mic_control":
                    gain = msg.get("gain")
                    muted = msg.get("muted")
                    audio_receiver.set_controls(
                        gain=float(gain) if gain is not None else None,
                        muted=bool(muted) if muted is not None else None,
                    )

        except WebSocketDisconnect:
            pass
        finally:
            active_sockets.discard(ws)
            clients.pop(cid, None)
            logger.info("Remote disconnected: %s [%s]", client_rec.name, peer_ip)

    @app.websocket("/ws/audio")
    async def audio_ws(
        ws: WebSocket,
        rate: int = Query(default=48000, ge=8000, le=96000),
        channels: int = Query(default=1, ge=1, le=2),
        client: str = Query(default="Android Mic"),
    ):
        await ws.accept()
        peer_ip = ws.client.host if ws.client else "unknown"
        session_label = f"{client} ({peer_ip})"

        if bridge_hub is not None:
            ok, detail = await bridge_hub.start_audio_relay(
                phone_ws=ws,
                client_name=session_label,
                sample_rate=rate,
                channels=channels,
            )
            if not ok:
                await ws.send_json({"type": "error", "message": detail})
                await ws.close(code=1011, reason="Audio bridge unavailable")
                return

            for rec in clients.values():
                if rec.ip == peer_ip:
                    rec.mic_active = True

            await ws.send_json({"type": "ready", "device": detail, "rate": rate, "channels": channels})
            try:
                while True:
                    packet = await ws.receive()
                    if packet.get("type") == "websocket.disconnect":
                        break
                    pcm = packet.get("bytes")
                    if pcm:
                        bridge_hub.forward_audio_pcm(pcm)
                    elif packet.get("text"):
                        try:
                            ctrl = json.loads(packet["text"])
                            if isinstance(ctrl, dict) and ctrl.get("type") == "mic_control":
                                audio_receiver.set_controls(
                                    gain=ctrl.get("gain"),
                                    muted=ctrl.get("muted"),
                                )
                        except Exception:
                            pass
            except WebSocketDisconnect:
                pass
            finally:
                await bridge_hub.stop_audio_relay(session_label)
                for rec in clients.values():
                    if rec.ip == peer_ip:
                        rec.mic_active = False
            return

        ok, detail = audio_receiver.start_session(
            client_name=session_label,
            sample_rate=rate,
            channels=channels,
        )
        if not ok:
            await ws.send_json({"type": "error", "message": detail})
            await ws.close(code=1011, reason="Audio receiver unavailable")
            return

        # Mark matching control client(s) as mic-active
        for rec in clients.values():
            if rec.ip == peer_ip:
                rec.mic_active = True

        await ws.send_json({"type": "ready", "device": detail, "rate": rate, "channels": channels})

        last_stats_sent = time.monotonic()
        stats_fn = getattr(audio_receiver, "get_stream_stats", None)

        try:
            while True:
                packet = await ws.receive()
                if packet.get("type") == "websocket.disconnect":
                    break
                pcm = packet.get("bytes")
                if pcm:
                    audio_receiver.push_pcm(pcm)
                    now = time.monotonic()
                    if callable(stats_fn) and now - last_stats_sent >= 0.14:
                        last_stats_sent = now
                        await ws.send_json({"type": "stats", **stats_fn()})
                elif packet.get("text"):
                    try:
                        ctrl = json.loads(packet["text"])
                        if isinstance(ctrl, dict) and ctrl.get("type") == "mic_control":
                            audio_receiver.set_controls(
                                gain=ctrl.get("gain"),
                                muted=ctrl.get("muted"),
                            )
                    except Exception:
                        pass
        except WebSocketDisconnect:
            pass
        finally:
            audio_receiver.stop_session(client_name=session_label)
            for rec in clients.values():
                if rec.ip == peer_ip:
                    rec.mic_active = False

    if bridge_hub is not None:

        @app.websocket("/ws/bridge/control")
        async def bridge_control_ws(ws: WebSocket, token: str = Query(default="")):
            if not bridge_hub.validate_token(token):
                await ws.close(code=4403, reason="Invalid bridge token")
                return
            await bridge_hub.handle_control_ws(ws)

        @app.websocket("/ws/bridge/audio")
        async def bridge_audio_ws(ws: WebSocket, token: str = Query(default="")):
            if not bridge_hub.validate_token(token):
                await ws.close(code=4403, reason="Invalid bridge token")
                return
            await bridge_hub.handle_audio_ws(ws)

    return app
