#!/usr/bin/env bash
# Installs RemotePlus as a native clickable app in Linux Mint's Start Menu & Desktop
# (100% Docker-free! Uses a lightweight local Python venv + native X11 + PipeWire/PulseAudio).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
HOST_DIR="$ROOT_DIR/tv-box-host"
VENV_DIR="$HOST_DIR/.venv"
APP_DIR="$HOME/.local/share/applications"
ICON_PATH="$HOST_DIR/web_remote/icon.svg"
LAUNCH_SCRIPT="$ROOT_DIR/start-linux.sh"

echo "============================================================"
echo "  RemotePlus Native App Installer for Linux Mint (No Docker)"
echo "============================================================"

chmod +x "$LAUNCH_SCRIPT"

if [ ! -d "$VENV_DIR" ]; then
  echo "[1/3] Setting up local Python environment..."
  python3 -m venv "$VENV_DIR"
fi

echo "[2/3] Installing Python dependencies..."
"$VENV_DIR/bin/pip" install --upgrade pip >/dev/null
"$VENV_DIR/bin/pip" install -r "$HOST_DIR/requirements.txt"

echo "[3/3] Adding RemotePlus to Linux Mint Start Menu & Desktop..."
mkdir -p "$APP_DIR"

DESKTOP_CONTENT="[Desktop Entry]
Version=1.0
Type=Application
Name=RemotePlus
Comment=Wi-Fi Virtual Touchpad, Keyboard, Mic & TV Remote
Exec=$LAUNCH_SCRIPT
Icon=$ICON_PATH
Terminal=true
Categories=Utility;Network;AudioVideo;
StartupNotify=true
"

printf "%s" "$DESKTOP_CONTENT" > "$APP_DIR/remoteplus.desktop"
chmod +x "$APP_DIR/remoteplus.desktop"

if [ -d "$HOME/Desktop" ]; then
  printf "%s" "$DESKTOP_CONTENT" > "$HOME/Desktop/RemotePlus.desktop"
  chmod +x "$HOME/Desktop/RemotePlus.desktop"
fi

echo ""
echo "Done! You can now launch RemotePlus from your Linux Mint Menu or Desktop icon."
echo "If UFW firewall is enabled, allow local Wi-Fi ports once:"
echo "  sudo ufw allow 8765/tcp && sudo ufw allow 8443/tcp && sudo ufw allow 8766/udp && sudo ufw allow 5353/udp"
