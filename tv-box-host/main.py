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
import platform
import socket
import sys
from pathlib import Path

import uvicorn

from audio_receiver import AudioReceiver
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


def print_terminal_qr(url: str) -> None:
    """Render an ASCII QR code in the terminal for instant mobile browser pairing."""
    try:
        import qrcode  # type: ignore

        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        print("\nScan with phone camera for instant remote (or open RemotePlus Android app):")
        qr.print_ascii(invert=True)
    except Exception:
        print(f"\nOpen in mobile browser: {url}")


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

    lan_ip = get_local_ip()
    host_id = load_or_create_host_id(BASE_DIR)
    os_name = platform.system()
    session_type = detect_session_type()

    tls_pair = None
    active_https_port: int | None = None
    if not args.no_https and args.https_port > 0:
        tls_pair = ensure_local_tls_cert(BASE_DIR / ".certs", lan_ip, args.name)
        if tls_pair is not None:
            active_https_port = args.https_port

    input_controller = create_input_controller(dry_run=args.dry_run)
    audio_receiver = AudioReceiver(
        preferred_device=args.audio_device,
        allow_monitor_fallback=args.audio_monitor,
    )

    config = HostConfig(
        host_id=host_id,
        name=args.name,
        ip=lan_ip,
        port=args.port,
        https_port=active_https_port,
        mode="headless",
        apps_path=BASE_DIR / "apps.json",
        web_remote_dir=BASE_DIR / "web_remote",
    )

    app = create_app(
        config=config,
        input_controller=input_controller,
        audio_receiver=audio_receiver,
    )

    broadcaster = DiscoveryBroadcaster(
        ad=HostAdvertisement(
            host_id=host_id,
            name=args.name,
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

    print("=" * 72)
    print(f"  RemotePlus Wi-Fi Receiver Host  ({args.name})")
    print("=" * 72)
    print(f"  HTTP  Remote   : {http_url}")
    if https_url:
        print(f"  HTTPS Mic URL  : {https_url}   (use this in phone browser for Live Mic!)")
    print(f"  OS / Session   : {os_name} ({session_type})")
    print(f"  Input Backend  : {input_controller.backend_name}")
    print(f"  Wi-Fi Discovery: mDNS (_linuxtv._tcp.local.) + UDP :{UDP_DISCOVERY_PORT}")
    if audio_receiver.is_ready:
        if audio_receiver.paired_mic_name:
            badge = "VERIFIED ✓" if audio_receiver.mic_verified else "UNVERIFIED"
            print(f"  Virtual Mic    : {badge} -> {audio_receiver.device_name}")
            print(f"  Pick as PC Mic : {audio_receiver.paired_mic_name}")
        else:
            print(f"  Virtual Mic    : READY -> {audio_receiver.device_name}")
    else:
        print(f"  Virtual Mic    : STANDBY ({audio_receiver.status_reason})")
    print("=" * 72)
    if not args.no_qr:
        print_terminal_qr(https_url or http_url)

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
        broadcaster.stop()
        audio_receiver.close()
        input_controller.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
