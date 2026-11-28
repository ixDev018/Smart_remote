"""
Automatic local self-signed TLS certificate generator for RemotePlus.

Modern mobile browsers (Chrome on Android, Safari on iOS) require a secure context
(HTTPS) before allowing `navigator.mediaDevices.getUserMedia()` for microphone capture.
This module generates and caches a local X.509 certificate with Subject Alternative
Names (SAN) matching the host's current LAN IPv4 address so browser-based remotes can
stream live phone microphone audio over local Wi-Fi without needing `openssl` installed.
"""

from __future__ import annotations

import datetime
import ipaddress
import logging
import socket
from pathlib import Path
from typing import Optional

logger = logging.getLogger("remoteplus.tls")


def ensure_local_tls_cert(
    cert_dir: Path,
    lan_ip: str,
    hostname: Optional[str] = None,
) -> Optional[tuple[Path, Path]]:
    """
    Create or reuse a cached self-signed TLS cert+key covering `lan_ip`, `127.0.0.1`,
    and `localhost`. Regenerates automatically if the PC's LAN IP changes.
    """
    try:
        from cryptography import x509  # type: ignore
        from cryptography.hazmat.primitives import hashes, serialization  # type: ignore
        from cryptography.hazmat.primitives.asymmetric import rsa  # type: ignore
        from cryptography.x509.oid import NameOID  # type: ignore
    except Exception as exc:
        logger.warning(
            "cryptography not installed (%s); HTTPS browser-mic port disabled", exc
        )
        return None

    cert_dir.mkdir(parents=True, exist_ok=True)
    cert_path = cert_dir / "remoteplus-local.crt"
    key_path = cert_dir / "remoteplus-local.key"
    meta_path = cert_dir / "cert_ip.txt"

    # Reuse existing cert if IP matches and certificate is still valid
    if cert_path.exists() and key_path.exists() and meta_path.exists():
        try:
            cached_ip = meta_path.read_text(encoding="utf-8").strip()
            if cached_ip == lan_ip:
                existing = x509.load_pem_x509_certificate(cert_path.read_bytes())
                now_utc = datetime.datetime.now(datetime.timezone.utc)
                if existing.not_valid_after_utc > now_utc + datetime.timedelta(days=7):
                    return cert_path, key_path
        except Exception:
            pass

    host_label = (hostname or socket.gethostname() or "remoteplus").strip()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, f"RemotePlus Local ({lan_ip})"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "RemotePlus LAN"),
        ]
    )

    san_entries: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    if host_label:
        san_entries.append(x509.DNSName(f"{host_label}.local"))
    try:
        parsed_ip = ipaddress.ip_address(lan_ip)
        if str(parsed_ip) != "127.0.0.1":
            san_entries.append(x509.IPAddress(parsed_ip))
    except ValueError:
        pass

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=820))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )

    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    meta_path.write_text(lan_ip, encoding="utf-8")

    logger.info("Generated local HTTPS certificate for %s -> %s", lan_ip, cert_path)
    return cert_path, key_path
