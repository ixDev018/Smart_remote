"""
RemotePlus Lightweight Wi-Fi PC Receiver (Headless Companion Host).

Turns your Windows 11 or Linux PC into a Wi-Fi discoverable receiver for the
RemotePlus Android App and PWA (Virtual Touchpad, Virtual Keyboard, Speech-to-Text,
and Live Virtual Microphone).

Runs dual HTTP (`:8765`) + auto-generated self-signed HTTPS (`:8443`) so:
  - Android app and instant QR pairing work over HTTP `:8765`.
  - Mobile browsers (Chrome/Safari) can use the phone's real microphone over HTTPS `:8443`.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import platform
import socket
import sys
from pathlib import Path

import uvicorn

from audio_receiver import AudioReceiver
from bridge_hub import BridgeAudioProxy, BridgeHub, BridgeInputController
from discovery import (
    DiscoveryBroadcaster,
    HostAdvertisement,
    UDP_DISCOVERY_PORT,
    get_local_ip,
    load_or_create_host_id,
)
from input_controller import create_input_controller, detect_session_type
from server import HostConfig, create_app
from tls_helper import ensure_local_tls_cert

BASE_DIR = Path(__file__).resolve().parent


def get_bundle_dir() -> Path:
    """Return directory containing bundled read-only assets (works in dev and PyInstaller binary)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return BASE_DIR


def get_runtime_data_dir() -> Path:
    """Return writable directory for apps.json, .certs, and host ID."""
    if getattr(sys, "frozen", False):
        cfg = Path.home() / ".config" / "remoteplus"
        cfg.mkdir(parents=True, exist_ok=True)
        return cfg
    return BASE_DIR


def print_terminal_qr(url: str) -> None:
    """Render a crisp scannable QR code in the terminal for instant phone pairing."""
    try:
        import qrcode  # type: ignore

        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            border=2,
        )
        qr.add_data(url)
        qr.make(fit=True)
        print("\n  [ SCAN THIS QR CODE WITH YOUR PHONE CAMERA ]")
        qr.print_ascii(invert=True)
    except Exception:
        print(f"\n  Open in mobile browser: {url}")


def print_wizard_manual(
    host_name: str,
    os_name: str,
    session_type: str,
    input_backend: str,
    http_url: str,
    https_url: str | None,
    wizard_url: str,
    audio_receiver: AudioReceiver,
) -> None:
    """Print a clear step-by-step Quick Start Wizard & Manual directly in the terminal."""
    print()
    print("=" * 74)
    print(f"  REMOTEPLUS PAIRING WIZARD & MANUAL  —  {host_name}")
    print("=" * 74)
    print(f"  OS / Input     : {os_name} ({session_type}) · {input_backend}")
    print(f"  Wi-Fi Discovery: mDNS (_linuxtv._tcp.local.) + UDP :{UDP_DISCOVERY_PORT}")
    print(f"  Desktop Wizard : {wizard_url}")
    print("-" * 74)
    print("  STEP 1 · PAIR YOUR PHONE (same Wi-Fi network)")
    if https_url:
        print(f"    • Phone Browser (with Live Mic) : {https_url}")
        print("      (Tap 'Advanced -> Proceed' once to unlock phone microphone access)")
    print(f"    • Phone Browser (fast HTTP)     : {http_url}")
    print("    • RemotePlus Android App        : Auto-discovers this PC automatically")
    print()
    print("  STEP 2 · LANDSCAPE TOUCHPAD & KEYBOARD CONTROLS")
    print("    • Rotate phone sideways for Split Deck (PC Keyboard + Touchpad)")
    print("    • Tap [Split | Pad | Keys | TV & Mic] in top bar · [⇄] swaps sides")
    print("    • Touchpad : 1F move · Tap click · 2F tap right-click · 2F scroll")
    print("                 Double-tap & hold to drag · [⛶] locks fullscreen landscape")
    print("    • Keyboard : Tap Shift/Ctrl/Alt/Win for 1-shot, double-tap to lock")
    print("                 [Fn] = F1-F12 & shortcuts · [Sym] = symbols")
    print()
    print("  STEP 3 · PHONE AS WIRELESS PC MICROPHONE")
    if audio_receiver.is_ready and audio_receiver.paired_mic_name:
        badge = "VERIFIED ✓" if audio_receiver.mic_verified else "UNVERIFIED"
        print(f"    • Status       : {badge}")
        print(f"    • Pick in Apps : {audio_receiver.paired_mic_name}")
        print("    • On phone     : Open TV & Mic tab -> tap 'Go Live'")
    elif audio_receiver.is_ready:
        print(f"    • Output       : {audio_receiver.device_name}")
    else:
        print(f"    • Status       : STANDBY ({audio_receiver.status_reason})")
        if os_name == "Windows":
            print("    • Dedicated Mic: Run .\\setup_virtual_mic.ps1 (Admin PowerShell)")
    print()
    print("  STEP 4 · QUICK LAUNCH APPS")
    print("    • In TV & Mic tab, type any URL in [Go ↗] or tap [+ Add] / [Edit]")
    print("=" * 74)


def print_audio_devices() -> None:
    receiver = AudioReceiver(auto_setup_linux_virtual_mic=False)
    devices = receiver.list_output_devices()
    if not devices:
        print("No audio output devices found (ensure `sounddevice` is installed).")
        return
    print("\nAvailable Audio Output Devices (for Live Virtual Mic routing):")
    print("-" * 78)
    for dev in devices:
        tag = " [VIRTUAL CABLE]" if dev.is_virtual else ""
        api = f" [{dev.hostapi}]" if dev.hostapi else ""
        print(f"  [{dev.index:>2}] {dev.name}{api} ({dev.default_samplerate} Hz, {dev.max_output_channels} ch){tag}")
    print("-" * 78)
    print("Tip: On Windows, use Voicemeeter Input (enable B1 -> pick 'Voicemeeter Out B1' as Mic)")
    print("     or VB-Audio Virtual Cable ('CABLE Input' -> pick 'CABLE Output' as Mic).")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="RemotePlus Wi-Fi Receiver Host (Virtual Touchpad, Keyboard & Mic)"
    )
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8765, help="HTTP/WS port (default: 8765)")
    parser.add_argument(
        "--https-port",
        type=int,
        default=8443,
        help="HTTPS/WSS port for mobile browser microphone access (default: 8443)",
    )
    parser.add_argument(
        "--no-https",
        action="store_true",
        help="Disable the companion HTTPS port (HTTP-only mode)",
    )
    parser.add_argument(
        "--name",
        default=socket.gethostname(),
        help="Friendly PC name broadcast over Wi-Fi (default: system hostname)",
    )
    parser.add_argument(
        "--audio-device",
        default=None,
        help="Output audio device index or substring for Live Virtual Mic routing",
    )
    parser.add_argument(
        "--audio-monitor",
        action="store_true",
        help="Allow fallback to default PC speakers/headphones if no virtual cable is installed",
    )
    parser.add_argument(
        "--list-audio",
        action="store_true",
        help="List available audio output devices and exit",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log received touchpad/keyboard commands without injecting real OS input",
    )
    parser.add_argument(
        "--no-qr",
        action="store_true",
        help="Disable printing the terminal QR code on startup",
    )
    parser.add_argument(
        "--no-wizard",
        action="store_true",
        help="Do not auto-open the visual Pairing Wizard & QR page in the PC browser",
    )
    parser.add_argument(
        "--bridge-mode",
        action="store_true",
        help="Run server in Docker Hybrid Bridge mode (delegates input/mic/launch to RemotePlus.exe)",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging verbosity (default: INFO)",
    )
    return parser.parse_args(argv)


async def _serve_dual(
    app,
    host: str,
    http_port: int,
    https_port: int | None,
    tls_pair: tuple[Path, Path] | None,
    log_level: str,
) -> None:
    servers: list[uvicorn.Server] = []

    http_cfg = uvicorn.Config(
        app,
        host=host,
        port=http_port,
        log_level=log_level,
        access_log=False,
    )
    servers.append(uvicorn.Server(http_cfg))

    if https_port and tls_pair is not None:
        cert_path, key_path = tls_pair
        https_cfg = uvicorn.Config(
            app,
            host=host,
            port=https_port,
            ssl_certfile=str(cert_path),
            ssl_keyfile=str(key_path),
            log_level=log_level,
            access_log=False,
        )
        servers.append(uvicorn.Server(https_cfg))

    tasks = [asyncio.create_task(srv.serve()) for srv in servers]
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        for srv in servers:
            srv.should_exit = True
        await asyncio.gather(*tasks, return_exceptions=True)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.list_audio:
        print_audio_devices()
        return 0

    bridge_mode = args.bridge_mode or os.environ.get("REMOTEPLUS_BRIDGE_MODE", "").strip() in ("1", "true", "yes")
    lan_ip = os.environ.get("REMOTEPLUS_HOST_IP", "").strip() or get_local_ip()
    host_name = os.environ.get("REMOTEPLUS_HOST_NAME", "").strip() or args.name
    os_name = os.environ.get("REMOTEPLUS_HOST_OS", "").strip() or platform.system()
    session_type = "bridge" if bridge_mode else detect_session_type()

    bundle_dir = get_bundle_dir()
    runtime_dir = get_runtime_data_dir()

    apps_path_env = os.environ.get("REMOTEPLUS_APPS_PATH", "").strip()
    apps_path = Path(apps_path_env) if apps_path_env else (runtime_dir / "apps.json")
    apps_path.parent.mkdir(parents=True, exist_ok=True)
    host_id = load_or_create_host_id(apps_path.parent)

    tls_pair = None
    active_https_port: int | None = None
    if not args.no_https and args.https_port > 0:
        tls_pair = ensure_local_tls_cert(runtime_dir / ".certs", lan_ip, host_name)
        if tls_pair is not None:
            active_https_port = args.https_port

    bridge_hub: BridgeHub | None = None
    if bridge_mode:
        bridge_token = os.environ.get("REMOTEPLUS_BRIDGE_TOKEN", "").strip()
        bridge_hub = BridgeHub(expected_token=bridge_token)
        input_controller = BridgeInputController(bridge_hub)
        audio_receiver = BridgeAudioProxy(bridge_hub)
    else:
        input_controller = create_input_controller(dry_run=args.dry_run)
        audio_receiver = AudioReceiver(
            preferred_device=args.audio_device,
            allow_monitor_fallback=args.audio_monitor,
        )

    config = HostConfig(
        host_id=host_id,
        name=host_name,
        ip=lan_ip,
        port=args.port,
        https_port=active_https_port,
        mode="docker-bridge" if bridge_mode else "headless",
        apps_path=apps_path,
        web_remote_dir=bundle_dir / "web_remote",
        os_name_override=os_name,
        session_type_override=session_type,
    )

    app = create_app(
        config=config,
        input_controller=input_controller,
        audio_receiver=audio_receiver,
        bridge_hub=bridge_hub,
    )

    broadcaster: DiscoveryBroadcaster | None = None
    if not bridge_mode:
        broadcaster = DiscoveryBroadcaster(
            ad=HostAdvertisement(
                host_id=host_id,
                name=host_name,
                ip=lan_ip,
                port=args.port,
                os_name=os_name,
                session_type=session_type,
            ),
            mic_status_provider=lambda: (audio_receiver.is_ready, audio_receiver.device_name),
        )
        broadcaster.start()

    http_url = f"http://{lan_ip}:{args.port}"
    https_url = f"https://{lan_ip}:{active_https_port}" if active_https_port else None
    wizard_url = f"http://127.0.0.1:{args.port}/setup"

    print_wizard_manual(
        host_name=host_name,
        os_name=os_name,
        session_type=session_type,
        input_backend=input_controller.backend_name,
        http_url=http_url,
        https_url=https_url,
        wizard_url=wizard_url,
        audio_receiver=audio_receiver,
    )
    if not args.no_qr:
        print_terminal_qr(https_url or http_url)

    if not args.no_wizard and not bridge_mode:
        import threading
        import webbrowser

        def _open_wizard_delayed() -> None:
            import time

            time.sleep(0.9)
            try:
                webbrowser.open(wizard_url)
            except Exception:
                pass

        threading.Thread(target=_open_wizard_delayed, name="RemotePlus-OpenWizard", daemon=True).start()

    try:
        asyncio.run(
            _serve_dual(
                app=app,
                host=args.host,
                http_port=args.port,
                https_port=active_https_port,
                tls_pair=tls_pair,
                log_level=args.log_level.lower(),
            )
        )
    except KeyboardInterrupt:
        pass
    finally:
        if broadcaster is not None:
            broadcaster.stop()
        audio_receiver.close()
        input_controller.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
