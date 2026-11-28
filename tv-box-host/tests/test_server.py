"""Automated unit & integration tests for RemotePlus PC receiver, discovery, and audio streaming."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

from fastapi.testclient import TestClient

HOST_DIR = Path(__file__).resolve().parent.parent
if str(HOST_DIR) not in sys.path:
    sys.path.insert(0, str(HOST_DIR))

from audio_receiver import AudioDeviceInfo, AudioReceiver
from bridge_hub import BridgeAudioProxy, BridgeHub, BridgeInputController
from discovery import DiscoveryBroadcaster, HostAdvertisement
from input_controller import InputController, NullInputBackend
from server import HostConfig, create_app
from tls_helper import ensure_local_tls_cert


class FakeAudioReceiver:
    """In-memory audio receiver double for verifying `/ws/audio` PCM streaming."""

    def __init__(self, ready: bool = True, device_name: str = "CABLE Input (Test)") -> None:
        self.is_ready = ready
        self.device_index = 1 if ready else None
        self.device_name = device_name
        self.paired_mic_name = "CABLE Output (Test)" if ready else ""
        self.mic_verified = ready
        self.status_reason = "Ready" if ready else "No virtual audio cable detected"
        self.is_streaming = False
        self.started_sessions: list[tuple[str, int, int]] = []
        self.received_pcm: list[bytes] = []
        self.controls: list[tuple[float | None, bool | None]] = []
        self.tone_played: int = 0

    def start_session(self, client_name: str, sample_rate: int = 48000, channels: int = 1):
        if not self.is_ready:
            return False, self.status_reason
        self.is_streaming = True
        self.started_sessions.append((client_name, sample_rate, channels))
        return True, self.device_name

    def push_pcm(self, pcm_bytes: bytes) -> None:
        self.received_pcm.append(pcm_bytes)

    def stop_session(self, client_name: str | None = None) -> None:
        self.is_streaming = False

    def set_controls(self, gain: float | None = None, muted: bool | None = None) -> None:
        self.controls.append((gain, muted))

    def list_clean_output_devices(self) -> list[AudioDeviceInfo]:
        return [
            AudioDeviceInfo(1, "CABLE Input (Test)", "Windows WASAPI", 2, 48000, True),
            AudioDeviceInfo(2, "Speakers (Test)", "Windows WASAPI", 2, 48000, False),
        ]

    def set_output_device(self, selector: int | str) -> tuple[bool, str]:
        if str(selector) == "2":
            self.device_index = 2
            self.device_name = "Speakers (Test)"
            self.is_ready = True
            return True, self.device_name
        return False, "Not found"

    def play_test_tone(self) -> tuple[bool, str]:
        self.tone_played += 1
        return True, f"Played test tone to {self.device_name}"

    def verify_current_device(self) -> tuple[bool, str]:
        return self.mic_verified, f"Verified {self.paired_mic_name}"

    def get_stream_stats(self) -> dict:
        return {
            "streaming": self.is_streaming,
            "packets": len(self.received_pcm),
            "pc_level": 0.4,
            "in_rate": 48000,
            "out_rate": 48000,
            "device": self.device_name,
        }


def _make_test_env(tmp_path: Path, audio_ready: bool = True):
    backend = NullInputBackend()
    home_calls: list[bool] = []
    launched_urls: list[str] = []

    controller = InputController(backend, on_home=lambda: home_calls.append(True))
    audio = FakeAudioReceiver(ready=audio_ready)
    config = HostConfig(
        host_id="rp-test-001",
        name="TEST-DESKTOP",
        ip="192.168.1.50",
        port=8765,
        mode="headless",
        apps_path=tmp_path / "apps.json",
        web_remote_dir=HOST_DIR / "web_remote",
    )
    app = create_app(
        config=config,
        input_controller=controller,
        audio_receiver=audio,
        on_launch_url=lambda u: launched_urls.append(u),
    )
    return TestClient(app), backend, audio, home_calls, launched_urls


def test_subpixel_mouse_and_scroll_accumulation():
    backend = NullInputBackend()
    ctrl = InputController(backend)

    # Three 0.4px drags = 1.2px -> emits exactly one 1px move, retains 0.2px remainder
    ctrl.move_mouse(0.4, 0.0)
    ctrl.move_mouse(0.4, 0.0)
    ctrl.move_mouse(0.4, 0.0)
    assert backend.events == [("move", 1, 0)]

    # Adding 0.8px hits 1.0px exact -> emits another 1px move
    ctrl.move_mouse(0.8, -1.5)
    assert backend.events[-1] == ("move", 1, -1)

    ctrl.scroll(dy=0.6)
    ctrl.scroll(dy=0.6)
    assert backend.events[-1] == ("scroll", 0, 1)


def test_pwa_routes_and_api_info(tmp_path: Path):
    client, _, _, _, _ = _make_test_env(tmp_path)

    for path in ("/", "/setup", "/style.css", "/app.js", "/mic-worklet.js", "/manifest.json", "/sw.js", "/icon.svg"):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} failed with {resp.status_code}"

    qr_http = client.get("/api/qr.svg?mode=http")
    assert qr_http.status_code == 200
    assert "image/svg+xml" in qr_http.headers["content-type"]
    assert "<svg" in qr_http.text and "#ffffff" in qr_http.text

    qr_auto = client.get("/api/qr.svg?mode=auto")
    assert qr_auto.status_code == 200
    assert "<svg" in qr_auto.text

    info = client.get("/api/info").json()
    assert info["id"] == "rp-test-001"
    assert info["name"] == "TEST-DESKTOP"
    assert info["mic_ready"] is True
    assert info["mic_device"] == "CABLE Input (Test)"
    assert info["connected_clients"] == 0

    apps = client.get("/api/apps").json()
    assert len(apps["items"]) == 2
    assert apps["items"][0]["name"] == "YouTube"
    assert apps["items"][0]["url"] == "https://www.youtube.com"


def test_websocket_control_protocol(tmp_path: Path):
    client, backend, audio, home_calls, launched_urls = _make_test_env(tmp_path)

    with client.websocket_connect("/ws") as ws:
        # Must immediately sync apps.json and host_info on connect
        apps_msg = ws.receive_json()
        assert apps_msg["type"] == "apps"
        assert any(item["name"] == "YouTube" and item["url"] == "https://www.youtube.com" for item in apps_msg["items"])

        host_msg = ws.receive_json()
        assert host_msg["type"] == "host_info"
        assert host_msg["name"] == "TEST-DESKTOP"

        # Identify client & verify /api/clients tracks it
        ws.send_json({"type": "hello", "client_name": "Pixel 9", "platform": "android"})
        ws.send_json({"type": "ping", "ts": 123456})
        pong = ws.receive_json()
        assert pong == {"type": "pong", "ts": 123456}

        clients_resp = client.get("/api/clients").json()["clients"]
        assert len(clients_resp) == 1
        assert clients_resp[0]["name"] == "Pixel 9"
        assert clients_resp[0]["platform"] == "android"

        # Exercise all spec + extended keyboard emulator commands
        ws.send_json({"type": "key", "code": "UP"})
        ws.send_json({"type": "key", "code": "VOLUME_UP"})
        ws.send_json({"type": "key", "code": "F11"})
        ws.send_json({"type": "key", "code": "PRINT_SCREEN"})
        ws.send_json({"type": "key", "code": "HOME"})
        ws.send_json({"type": "hotkey", "keys": ["ctrl", "c"]})
        ws.send_json({"type": "hotkey", "keys": ["ctrl", "shift", "escape"]})
        ws.send_json({"type": "hotkey", "keys": ["alt", "f4"]})
        ws.send_json({"type": "text", "value": "hello world"})
        ws.send_json({"type": "move", "dx": 12.0, "dy": -7.0})
        ws.send_json({"type": "click", "button": "right"})
        ws.send_json({"type": "mouse_down", "button": "left"})
        ws.send_json({"type": "mouse_up", "button": "left"})
        ws.send_json({"type": "scroll", "dy": 3.0, "dx": -1.0})
        ws.send_json({"type": "launch", "url": "https://www.youtube.com"})
        assert ws.receive_json()["ok"] is True
        ws.send_json({"type": "launch", "url": "twitch.tv/shroud"})
        assert ws.receive_json()["ok"] is True
        ws.send_json({"type": "mic_control", "gain": 1.5, "muted": True})

        # Also test direct HTTP POST /api/launch endpoint
        launch_http = client.post("/api/launch", json={"url": "netflix.com"})
        assert launch_http.status_code == 200
        assert launch_http.json() == {"ok": True, "url": "https://netflix.com"}

        # Flush with one final ping to guarantee all messages were processed
        ws.send_json({"type": "ping", "ts": 999})
        assert ws.receive_json()["ts"] == 999

    assert ("key", "UP") in backend.events
    assert ("key", "VOLUME_UP") in backend.events
    assert ("key", "F11") in backend.events
    assert ("key", "PRINT_SCREEN") in backend.events
    assert home_calls == [True]
    assert ("hotkey", ("ctrl", "c")) in backend.events
    assert ("hotkey", ("ctrl", "shift", "escape")) in backend.events
    assert ("hotkey", ("alt", "f4")) in backend.events
    assert ("text", "hello world") in backend.events
    assert ("move", 12, -7) in backend.events
    assert ("click", "right") in backend.events
    assert ("mouse_down", "left") in backend.events
    assert ("mouse_up", "left") in backend.events
    assert ("scroll", -1, 3) in backend.events
    assert launched_urls == ["https://www.youtube.com", "https://twitch.tv/shroud", "https://netflix.com"]
    assert audio.controls == [(1.5, True)]


def test_quick_launch_apps_crud_and_ws_sync(tmp_path: Path):
    client, _, _, _, _ = _make_test_env(tmp_path)

    with client.websocket_connect("/ws") as ws:
        # Consume initial apps + host_info
        assert ws.receive_json()["type"] == "apps"
        assert ws.receive_json()["type"] == "host_info"

        # 1. Add new quick launch app (auto-normalizes missing https://)
        add_resp = client.post("/api/apps", json={"name": "Twitch", "url": "twitch.tv"})
        assert add_resp.status_code == 201
        items = add_resp.json()["items"]
        assert len(items) == 3
        assert items[2] == {"name": "Twitch", "url": "https://twitch.tv"}
        broadcast = ws.receive_json()
        assert broadcast == {"type": "apps", "items": items}

        # 2. Edit existing "Custom Stream" by name and link
        upd_resp = client.put(
            "/api/apps/1",
            json={"name": "Plex Media", "url": "http://192.168.1.10:32400/web"},
        )
        assert upd_resp.status_code == 200
        items = upd_resp.json()["items"]
        assert items[1] == {"name": "Plex Media", "url": "http://192.168.1.10:32400/web"}
        assert ws.receive_json()["items"][1]["name"] == "Plex Media"

        # 3. Reject unsafe schemes
        bad_resp = client.post("/api/apps", json={"name": "Bad", "url": "javascript:alert(1)"})
        assert bad_resp.status_code == 400

        # 4. Delete apps and verify empty list persists cleanly without resurrecting defaults
        for _ in range(3):
            del_resp = client.delete("/api/apps/0")
            assert del_resp.status_code == 200
            ws.receive_json()

        assert client.get("/api/apps").json()["items"] == []
        persisted = json.loads((tmp_path / "apps.json").read_text(encoding="utf-8"))
        assert persisted == []


def test_websocket_live_virtual_mic_stream(tmp_path: Path):
    client, _, audio, _, _ = _make_test_env(tmp_path, audio_ready=True)

    pcm_chunk_1 = b"\x01\x02" * 960
    pcm_chunk_2 = b"\x03\x04" * 960

    with client.websocket_connect("/ws/audio?rate=48000&channels=1&client=Pixel+9") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        assert ready["device"] == "CABLE Input (Test)"
        assert ready["rate"] == 48000

        ws.send_bytes(pcm_chunk_1)
        ws.send_bytes(pcm_chunk_2)

    assert len(audio.started_sessions) == 1
    assert audio.started_sessions[0][1] == 48000
    assert audio.received_pcm == [pcm_chunk_1, pcm_chunk_2]
    assert audio.is_streaming is False


def test_websocket_live_mic_reports_error_when_no_virtual_cable(tmp_path: Path):
    client, _, _, _, _ = _make_test_env(tmp_path, audio_ready=False)

    with client.websocket_connect("/ws/audio?rate=48000&channels=1") as ws:
        err = ws.receive_json()
        assert err["type"] == "error"
        assert "virtual audio cable" in err["message"].lower()


def test_audio_device_picker_and_test_tone(tmp_path: Path):
    client, _, audio, _, _ = _make_test_env(tmp_path, audio_ready=True)

    devs = client.get("/api/audio/devices").json()
    assert devs["selected_index"] == 1
    assert len(devs["devices"]) == 2

    sw = client.post("/api/audio/device", json={"device": 2})
    assert sw.status_code == 200
    assert sw.json()["device"] == "Speakers (Test)"

    tone = client.post("/api/audio/test-tone")
    assert tone.status_code == 200
    assert audio.tone_played == 1

    verify = client.post("/api/audio/verify")
    assert verify.status_code == 200
    assert verify.json()["verified"] is True


def test_local_tls_certificate_generation(tmp_path: Path):
    pair = ensure_local_tls_cert(tmp_path / ".certs", "192.168.1.50", "TEST-PC")
    assert pair is not None
    cert_path, key_path = pair
    assert cert_path.is_file() and key_path.is_file()
    # Second call reuses cached cert
    pair2 = ensure_local_tls_cert(tmp_path / ".certs", "192.168.1.50", "TEST-PC")
    assert pair2 == pair


def test_docker_bridge_mode_control_rpc_and_audio_relay(tmp_path: Path):
    """Real end-to-end TCP test: Uvicorn (Docker bridge mode) <-> HostBridgeClient <-> Phone WS."""
    import asyncio
    import threading
    import time
    import httpx
    import uvicorn
    import websockets

    launcher_dir = HOST_DIR.parent / "desktop-launcher"
    if str(launcher_dir) not in sys.path:
        sys.path.insert(0, str(launcher_dir))
    from host_bridge import HostBridgeClient

    # Pick a free local port
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()

    hub = BridgeHub(expected_token="secret-bridge-token")
    config = HostConfig(
        host_id="rp-docker-001",
        name="DOCKER-PC",
        ip="192.168.1.50",
        port=port,
        https_port=8443,
        mode="docker-bridge",
        apps_path=tmp_path / "apps.json",
        web_remote_dir=HOST_DIR / "web_remote",
    )
    app = create_app(
        config=config,
        input_controller=BridgeInputController(hub),
        audio_receiver=BridgeAudioProxy(hub),
        bridge_hub=hub,
    )

    uv_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(uv_config)
    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()

    # Wait for server socket
    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started

    fake_backend = NullInputBackend()
    fake_input = InputController(fake_backend)
    fake_audio = FakeAudioReceiver(ready=True, device_name="SteelSeries Sonar - Microphone")

    bridge = HostBridgeClient(
        server_host="127.0.0.1",
        server_port=port,
        token="secret-bridge-token",
        input_controller=fake_input,
        audio_receiver=fake_audio,
    )
    bridge.start()

    try:
        # Wait for HostBridgeClient to connect and announce bridge_hello
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            info = httpx.get(f"http://127.0.0.1:{port}/api/info", timeout=2.0).json()
            if info.get("bridge_connected") and info.get("mic_ready"):
                break
            time.sleep(0.05)

        assert info["bridge_mode"] is True
        assert info["bridge_connected"] is True
        assert info["mic_ready"] is True
        assert info["mic_paired_input"] == "CABLE Output (Test)"

        # Verify RPC endpoints flow Docker -> HostBridgeClient -> Docker
        devs = httpx.get(f"http://127.0.0.1:{port}/api/audio/devices", timeout=3.0).json()
        assert len(devs["devices"]) == 2
        verify = httpx.post(f"http://127.0.0.1:{port}/api/audio/verify", timeout=3.0).json()
        assert verify["verified"] is True
        tone = httpx.post(f"http://127.0.0.1:{port}/api/audio/test-tone", timeout=3.0).json()
        assert tone["ok"] is True
        assert fake_audio.tone_played == 1

        # Verify Phone WS -> Docker -> HostBridgeClient input & live PCM audio relay
        async def _exercise_phone():
            # Reject invalid bridge token
            try:
                async with websockets.connect(f"ws://127.0.0.1:{port}/ws/bridge/control?token=bad"):
                    assert False, "Should have rejected invalid bridge token"
            except Exception:
                pass

            async with websockets.connect(f"ws://127.0.0.1:{port}/ws") as phone_ws:
                assert json.loads(await phone_ws.recv())["type"] == "apps"
                assert json.loads(await phone_ws.recv())["type"] == "host_info"
                await phone_ws.send(json.dumps({"type": "move", "dx": 9.0, "dy": -4.0}))
                await phone_ws.send(json.dumps({"type": "key", "code": "ENTER"}))
                await phone_ws.send(json.dumps({"type": "text", "value": "docker ok"}))
                await asyncio.sleep(0.15)

            async with websockets.connect(
                f"ws://127.0.0.1:{port}/ws/audio?rate=48000&channels=1&client=Phone"
            ) as audio_ws:
                ready = json.loads(await audio_ws.recv())
                assert ready["type"] == "ready"
                await audio_ws.send(b"\x11\x22" * 480)
                await asyncio.sleep(0.15)

        asyncio.run(_exercise_phone())

        assert ("move", 9, -4) in fake_backend.events
        assert ("key", "ENTER") in fake_backend.events
        assert ("text", "docker ok") in fake_backend.events
        assert fake_audio.received_pcm == [b"\x11\x22" * 480]
    finally:
        bridge.stop()
        server.should_exit = True
        srv_thread.join(timeout=3.0)


def test_udp_lan_discovery_beacon():
    # Pick a free UDP port for isolated testing
    probe_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe_sock.bind(("127.0.0.1", 0))
    test_udp_port = probe_sock.getsockname()[1]
    probe_sock.close()

    ad = HostAdvertisement(
        host_id="rp-udp-test",
        name="LIVING-ROOM-PC",
        ip="192.168.1.99",
        port=8765,
        os_name="Windows",
        session_type="win32",
    )
    broadcaster = DiscoveryBroadcaster(
        ad=ad,
        mic_status_provider=lambda: (True, "CABLE Input"),
        udp_port=test_udp_port,
        enable_mdns=False,
    )
    broadcaster.start()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as cli:
            cli.settimeout(2.0)
            cli.sendto(
                json.dumps({"discover": "remoteplus", "client": "TestPhone"}).encode("utf-8"),
                ("127.0.0.1", test_udp_port),
            )
            raw, _ = cli.recvfrom(2048)
            reply = json.loads(raw.decode("utf-8"))
            assert reply["service"] == "remoteplus"
            assert reply["id"] == "rp-udp-test"
            assert reply["name"] == "LIVING-ROOM-PC"
            assert reply["ip"] == "192.168.1.99"
            assert reply["port"] == 8765
            assert reply["mic_ready"] is True
            assert reply["mic_device"] == "CABLE Input"
    finally:
        broadcaster.stop()
