"""
RemotePlus.exe — Native Windows System Tray Launcher & Docker Hardware Bridge.

Double-click workflow:
  1. Single-instance check: if RemotePlus.exe is already running, focuses/opens the
     Pairing Wizard & Scannable QR Code page right away.
  2. Starts the `remoteplus-server` Docker container (`docker compose up -d`), passing
     the PC's real LAN IP, Hostname, and per-session secure Bridge Token so Docker
     serves the PWA, HTTPS SAN cert, Quick Launch DB, and Scannable QR code cleanly.
  3. Runs native Windows Wi-Fi Discovery (mDNS `_linuxtv._tcp.local.` + UDP `:8766`).
  4. Runs native Windows Hardware Bridge (`HostBridgeClient` -> `pynput`, verified
     Windows WASAPI virtual microphone, and `os.startfile` browser launcher).
  5. Opens the visual Pairing Wizard + QR Code in your browser and stays cleanly in
     the Windows System Tray until you choose Quit.
"""

from __future__ import annotations

import ctypes
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Optional

# Ensure sibling `tv-box-host/` modules resolve cleanly during dev runs as well as PyInstaller builds
_THIS_DIR = Path(__file__).resolve().parent
_HOST_MODULE_DIR = _THIS_DIR.parent / "tv-box-host"
if _HOST_MODULE_DIR.is_dir() and str(_HOST_MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(_HOST_MODULE_DIR))

import pystray

from audio_receiver import AudioReceiver
from discovery import (
    DiscoveryBroadcaster,
    HostAdvertisement,
    get_local_ip,
    load_or_create_host_id,
)
from host_bridge import HostBridgeClient
from input_controller import create_input_controller, detect_session_type
from make_icon import create_remoteplus_image

HTTP_PORT = 8765
HTTPS_PORT = 8443
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

logger = logging.getLogger("remoteplus.launcher")


def show_windows_alert(title: str, message: str, is_error: bool = False) -> None:
    """Display a clean native Windows dialog box (since RemotePlus.exe runs windowless)."""
    if os.name == "nt":
        flags = 0x10 if is_error else 0x40
        try:
            ctypes.windll.user32.MessageBoxW(None, message, title, flags)
            return
        except Exception:
            pass
    print(f"[{title}] {message}")


def find_project_root() -> Optional[Path]:
    """Locate the directory containing `docker-compose.yml`."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend([exe_dir, exe_dir.parent, exe_dir.parent.parent])
    candidates.extend([Path.cwd(), _THIS_DIR.parent, _THIS_DIR])

    seen: set[Path] = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        if (path / "docker-compose.yml").is_file():
            return path
    return None


def acquire_single_instance_mutex() -> tuple[bool, Optional[int]]:
    """Prevent duplicate tray instances; return False if RemotePlus.exe is already running."""
    if os.name != "nt":
        return True, None
    try:
        mutex_name = "Local\\RemotePlusDesktopLauncherMutex"
        handle = ctypes.windll.kernel32.CreateMutexW(None, False, mutex_name)
        last_err = ctypes.windll.kernel32.GetLastError()
        ERROR_ALREADY_EXISTS = 183
        if last_err == ERROR_ALREADY_EXISTS:
            return False, handle
        return True, handle
    except Exception:
        return True, None


def run_hidden(cmd: list[str], cwd: Path, env: dict[str, str], timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
        check=False,
    )


def ensure_docker_ready(project_root: Path, env: dict[str, str], status_cb) -> tuple[bool, str]:
    """Verify Docker CLI & daemon are reachable; auto-launch Docker Desktop on Windows if stopped."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return (
            False,
            "Docker CLI was not found on PATH.\n\n"
            "Install Docker Desktop for Windows from https://www.docker.com/products/docker-desktop/ "
            "and launch RemotePlus.exe again.",
        )

    probe = run_hidden([docker_bin, "info"], cwd=project_root, env=env, timeout=15)
    if probe.returncode == 0:
        return True, ""

    # Attempt to start Docker Desktop automatically on Windows
    desktop_candidates = [
        Path(r"C:\Program Files\Docker\Docker\Docker Desktop.exe"),
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker" / "Docker" / "Docker Desktop.exe",
    ]
    launched = False
    for exe in desktop_candidates:
        if exe.is_file():
            status_cb("Starting Docker Desktop…")
            try:
                subprocess.Popen([str(exe)], creationflags=CREATE_NO_WINDOW)
                launched = True
                break
            except Exception as exc:
                logger.warning("Could not launch Docker Desktop: %s", exc)

    if not launched:
        return (
            False,
            "Docker Engine is not running.\n\n"
            "Please open Docker Desktop, wait until it shows 'Engine running', "
            "then double-click RemotePlus.exe again.",
        )

    # Wait up to 60s for Docker Engine to finish booting
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        time.sleep(2.5)
        check = run_hidden([docker_bin, "info"], cwd=project_root, env=env, timeout=10)
        if check.returncode == 0:
            return True, ""

    return (
        False,
        "Docker Desktop was launched, but the Docker Engine is still starting.\n\n"
        "Wait a few seconds until Docker Desktop is ready, then open RemotePlus.exe again.",
    )


def wait_for_server_http(port: int = HTTP_PORT, timeout_sec: float = 45.0) -> bool:
    url = f"http://127.0.0.1:{port}/api/info"
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


class RemotePlusTrayApp:
    """Manages Docker lifecycle, Windows hardware bridge, Wi-Fi discovery, and System Tray UI."""

    def __init__(self, project_root: Path, log_path: Path) -> None:
        self.project_root = project_root
        self.log_path = log_path
        self.lan_ip = get_local_ip()
        self.host_name = socket.gethostname()
        self.bridge_token = secrets.token_urlsafe(24)

        self.input_controller = create_input_controller(dry_run=False)
        self.audio_receiver = AudioReceiver()
        self.broadcaster: Optional[DiscoveryBroadcaster] = None
        self.bridge_client: Optional[HostBridgeClient] = None
        self.tray_icon: Optional[pystray.Icon] = None
        self._shutting_down = False
        self._status_text = "Starting…"

    def _compose_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.update(
            {
                "REMOTEPLUS_HTTP_PORT": str(HTTP_PORT),
                "REMOTEPLUS_HTTPS_PORT": str(HTTPS_PORT),
                "REMOTEPLUS_HOST_IP": self.lan_ip,
                "REMOTEPLUS_HOST_NAME": self.host_name,
                "REMOTEPLUS_HOST_OS": "Windows" if os.name == "nt" else os.uname().sysname,
                "REMOTEPLUS_BRIDGE_TOKEN": self.bridge_token,
            }
        )
        return env

    def _seed_persistent_data(self) -> None:
        """Ensure tv-box-host/data/apps.json exists before Docker mounts it."""
        host_dir = self.project_root / "tv-box-host"
        data_dir = host_dir / "data"
        certs_dir = host_dir / ".certs"
        data_dir.mkdir(parents=True, exist_ok=True)
        certs_dir.mkdir(parents=True, exist_ok=True)

        src_apps = host_dir / "apps.json"
        dst_apps = data_dir / "apps.json"
        if not dst_apps.exists() and src_apps.is_file():
            try:
                shutil.copy2(src_apps, dst_apps)
            except Exception as exc:
                logger.warning("Could not copy default apps.json: %s", exc)

    def _set_status(self, text: str) -> None:
        self._status_text = text
        logger.info("Status: %s", text)
        if self.tray_icon is not None:
            self.tray_icon.title = f"RemotePlus — {text}"

    def _start_docker_container(self, force_rebuild: bool = False) -> tuple[bool, str]:
        env = self._compose_env()
        ok, err = ensure_docker_ready(self.project_root, env, self._set_status)
        if not ok:
            return False, err

        self._seed_persistent_data()
        cmd = ["docker", "compose", "up", "-d"]
        if force_rebuild:
            cmd.extend(["--build", "--force-recreate"])
            self._set_status("Rebuilding Docker container…")
        else:
            self._set_status("Starting Docker server container…")

        res = run_hidden(cmd, cwd=self.project_root, env=env, timeout=420)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "Unknown docker compose error").strip()
            logger.error("docker compose up failed:\n%s", detail)
            return False, f"Failed to start Docker container:\n\n{detail[:600]}"

        self._set_status("Waiting for RemotePlus server…")
        if not wait_for_server_http(HTTP_PORT, timeout_sec=45.0):
            return (
                False,
                "Docker container started, but http://127.0.0.1:8765 did not respond in time.\n"
                "Check `docker logs remoteplus-server` for details.",
            )
        return True, ""

    def _start_host_services(self) -> None:
        data_dir = self.project_root / "tv-box-host" / "data"
        host_id = load_or_create_host_id(data_dir)

        if self.broadcaster is None:
            self.broadcaster = DiscoveryBroadcaster(
                ad=HostAdvertisement(
                    host_id=host_id,
                    name=self.host_name,
                    ip=self.lan_ip,
                    port=HTTP_PORT,
                    os_name="Windows" if os.name == "nt" else "Linux",
                    session_type=detect_session_type(),
                ),
                mic_status_provider=lambda: (
                    self.audio_receiver.is_ready,
                    self.audio_receiver.paired_mic_name or self.audio_receiver.device_name,
                ),
            )
            self.broadcaster.start()

        if self.bridge_client is not None:
            self.bridge_client.stop()

        self.bridge_client = HostBridgeClient(
            server_host="127.0.0.1",
            server_port=HTTP_PORT,
            token=self.bridge_token,
            input_controller=self.input_controller,
            audio_receiver=self.audio_receiver,
            on_connection_changed=self._on_bridge_state,
        )
        self.bridge_client.start()

    def _on_bridge_state(self, connected: bool) -> None:
        if self._shutting_down:
            return
        if connected:
            self._set_status(f"Ready ({self.lan_ip}:{HTTP_PORT})")
        else:
            self._set_status("Reconnecting bridge…")

    def _boot_async(self) -> None:
        ok, err = self._start_docker_container(force_rebuild=False)
        if not ok:
            self._set_status("Startup error")
            show_windows_alert("RemotePlus Startup Error", err, is_error=True)
            self.quit()
            return

        self._start_host_services()
        self._set_status(f"Ready ({self.lan_ip}:{HTTP_PORT})")

        # Wait briefly so bridge_hello populates verified mic status before opening Wizard
        time.sleep(0.8)
        self.open_wizard()

    def open_wizard(self, *_args) -> None:
        webbrowser.open(f"http://127.0.0.1:{HTTP_PORT}/setup")

    def open_remote_local(self, *_args) -> None:
        webbrowser.open(f"http://127.0.0.1:{HTTP_PORT}/")

    def verify_mic_action(self, *_args) -> None:
        def _worker() -> None:
            ok, message = self.audio_receiver.verify_current_device()
            show_windows_alert(
                "RemotePlus Wireless Mic Check",
                message,
                is_error=not ok,
            )

        threading.Thread(target=_worker, daemon=True).start()

    def restart_docker_action(self, *_args) -> None:
        def _worker() -> None:
            if self.bridge_client is not None:
                self.bridge_client.stop()
            ok, err = self._start_docker_container(force_rebuild=True)
            if not ok:
                show_windows_alert("RemotePlus Docker Rebuild Error", err, is_error=True)
                return
            self._start_host_services()
            self._set_status(f"Ready ({self.lan_ip}:{HTTP_PORT})")
            self.open_wizard()

        threading.Thread(target=_worker, daemon=True).start()

    def open_log_action(self, *_args) -> None:
        try:
            if os.name == "nt" and hasattr(os, "startfile"):
                os.startfile(str(self.log_path))  # type: ignore[attr-defined]
            else:
                webbrowser.open(self.log_path.as_uri())
        except Exception:
            pass

    def quit(self, *_args) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        self._set_status("Shutting down…")

        if self.bridge_client is not None:
            self.bridge_client.stop()
        if self.broadcaster is not None:
            self.broadcaster.stop()
        self.audio_receiver.close()
        self.input_controller.close()

        # Stop the Docker container cleanly so ports 8765/8443 are freed on exit
        try:
            run_hidden(
                ["docker", "compose", "stop"],
                cwd=self.project_root,
                env=self._compose_env(),
                timeout=25,
            )
        except Exception as exc:
            logger.debug("docker compose stop skipped: %s", exc)

        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass

    def run(self) -> None:
        icon_img = create_remoteplus_image(64)
        menu = pystray.Menu(
            pystray.MenuItem("Open Pairing Wizard & QR Code", self.open_wizard, default=True),
            pystray.MenuItem("Open Remote UI (Browser)", self.open_remote_local),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Verify Wireless Mic Loopback", self.verify_mic_action),
            pystray.MenuItem("Rebuild & Restart Docker Server", self.restart_docker_action),
            pystray.MenuItem("Open Launcher Log", self.open_log_action),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit RemotePlus", self.quit),
        )
        self.tray_icon = pystray.Icon(
            name="RemotePlus",
            icon=icon_img,
            title="RemotePlus — Starting…",
            menu=menu,
        )

        threading.Thread(target=self._boot_async, name="RemotePlus-Boot", daemon=True).start()
        self.tray_icon.run()


def main() -> int:
    project_root = find_project_root()
    if project_root is None:
        show_windows_alert(
            "RemotePlus Setup Error",
            "Could not find docker-compose.yml.\n\n"
            "Keep RemotePlus.exe inside the RemotePlus project folder (next to docker-compose.yml).",
            is_error=True,
        )
        return 1

    log_path = project_root / "remoteplus-launcher.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(log_path, encoding="utf-8"),
        ],
    )

    is_first, _mutex_handle = acquire_single_instance_mutex()
    if not is_first:
        logger.info("RemotePlus.exe already running — opening Pairing Wizard")
        webbrowser.open(f"http://127.0.0.1:{HTTP_PORT}/setup")
        return 0

    app = RemotePlusTrayApp(project_root=project_root, log_path=log_path)
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
