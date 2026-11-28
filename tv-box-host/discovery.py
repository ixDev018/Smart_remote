"""
Zero-config local Wi-Fi device discovery broadcaster for RemotePlus:
  1. Zeroconf / mDNS service advertisement (`_linuxtv._tcp.local.`) with TXT host metadata.
  2. Lightweight UDP discovery responder on port `8766` so Android devices find this PC in
     <100ms even on Wi-Fi routers that drop or throttle mDNS multicast packets.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger("remoteplus.discovery")

MDNS_SERVICE_TYPE = "_linuxtv._tcp.local."
UDP_DISCOVERY_PORT = 8766


def get_local_ip() -> str:
    """Determine the primary local LAN IPv4 address used to reach the local network."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip:
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def load_or_create_host_id(base_dir: Path) -> str:
    """Persist a stable machine ID so paired Android remotes recognize this PC across IP changes."""
    id_file = base_dir / ".remoteplus_host_id"
    try:
        if id_file.exists():
            existing = id_file.read_text(encoding="utf-8").strip()
            if existing:
                return existing
    except Exception:
        pass

    new_id = f"rp-{uuid.uuid5(uuid.NAMESPACE_DNS, f'{socket.gethostname()}-{uuid.getnode()}').hex[:12]}"
    try:
        id_file.write_text(new_id, encoding="utf-8")
    except Exception:
        pass
    return new_id


@dataclass
class HostAdvertisement:
    host_id: str
    name: str
    ip: str
    port: int
    os_name: str
    session_type: str
    version: str = "1.0.0"


class DiscoveryBroadcaster:
    """Runs mDNS (Zeroconf) + UDP beacon responder simultaneously."""

    def __init__(
        self,
        ad: HostAdvertisement,
        mic_status_provider: Callable[[], tuple[bool, str]],
        udp_port: int = UDP_DISCOVERY_PORT,
        enable_mdns: bool = True,
    ) -> None:
        self._ad = ad
        self._mic_status_provider = mic_status_provider
        self._udp_port = udp_port
        self._enable_mdns = enable_mdns

        self._zeroconf = None
        self._service_info = None
        self._udp_socket: Optional[socket.socket] = None
        self._udp_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    @property
    def mdns_active(self) -> bool:
        return self._zeroconf is not None

    @property
    def udp_active(self) -> bool:
        return self._udp_thread is not None and self._udp_thread.is_alive()

    def start(self) -> None:
        self._stop_event.clear()
        if self._enable_mdns:
            self._start_mdns()
        self._start_udp_responder()

    def stop(self) -> None:
        self._stop_event.set()
        if self._udp_socket is not None:
            try:
                self._udp_socket.close()
            except Exception:
                pass
            self._udp_socket = None
        if self._udp_thread is not None:
            self._udp_thread.join(timeout=1.5)
            self._udp_thread = None

        if self._zeroconf is not None and self._service_info is not None:
            try:
                self._zeroconf.unregister_service(self._service_info)
            except Exception:
                pass
            try:
                self._zeroconf.close()
            except Exception:
                pass
        self._zeroconf = None
        self._service_info = None

    def _start_mdns(self) -> None:
        try:
            from zeroconf import ServiceInfo, Zeroconf  # type: ignore

            mic_ready, _ = self._mic_status_provider()
            safe_label = "".join(c if c.isalnum() or c in "-_" else "-" for c in self._ad.name)[:40] or "Host"
            service_name = f"RemotePlus-{safe_label}.{MDNS_SERVICE_TYPE}"

            properties = {
                b"id": self._ad.host_id.encode("utf-8"),
                b"name": self._ad.name.encode("utf-8"),
                b"os": self._ad.os_name.encode("utf-8"),
                b"session": self._ad.session_type.encode("utf-8"),
                b"mic": b"1" if mic_ready else b"0",
                b"ver": self._ad.version.encode("utf-8"),
            }

            info = ServiceInfo(
                type_=MDNS_SERVICE_TYPE,
                name=service_name,
                addresses=[socket.inet_aton(self._ad.ip)],
                port=self._ad.port,
                properties=properties,
                server=f"{safe_label}.local.",
            )
            zc = Zeroconf()
            zc.register_service(info, allow_name_change=True)
            self._zeroconf = zc
            self._service_info = info
            logger.info("mDNS registered: %s (%s:%d)", service_name, self._ad.ip, self._ad.port)
        except Exception as exc:
            logger.warning("mDNS broadcast unavailable (%s); UDP beacon still active", exc)

    def _start_udp_responder(self) -> None:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", self._udp_port))
            sock.settimeout(0.8)
            self._udp_socket = sock
        except Exception as exc:
            logger.warning("UDP discovery responder could not bind port %d: %s", self._udp_port, exc)
            return

        self._udp_thread = threading.Thread(
            target=self._udp_loop,
            name="RemotePlus-UdpDiscovery",
            daemon=True,
        )
        self._udp_thread.start()
        logger.info("UDP LAN discovery beacon listening on UDP :%d", self._udp_port)

    def _udp_loop(self) -> None:
        assert self._udp_socket is not None
        while not self._stop_event.is_set():
            try:
                data, addr = self._udp_socket.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break

            try:
                req = json.loads(data.decode("utf-8", errors="ignore"))
                if req.get("discover") != "remoteplus":
                    continue
                mic_ready, mic_device = self._mic_status_provider()
                reply = {
                    "service": "remoteplus",
                    "id": self._ad.host_id,
                    "name": self._ad.name,
                    "ip": self._ad.ip,
                    "port": self._ad.port,
                    "os": self._ad.os_name,
                    "session_type": self._ad.session_type,
                    "mic_ready": mic_ready,
                    "mic_device": mic_device,
                    "version": self._ad.version,
                }
                encoded = json.dumps(reply).encode("utf-8")
                self._udp_socket.sendto(encoded, addr)
            except Exception:
                continue
