#!/usr/bin/env bash
# One-command launcher for Linux Mint (X11/Wayland + PipeWire/PulseAudio)
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST_DIR="$ROOT_DIR/tv-box-host"
VENV_DIR="$HOST_DIR/.venv"

cd "$HOST_DIR"

if [ ! -d "$VENV_DIR" ]; then
  echo "[RemotePlus] Creating Python virtual environment..."
  python3 -m venv "$VENV_DIR"
  "$VENV_DIR/bin/pip" install --upgrade pip
  "$VENV_DIR/bin/pip" install -r requirements.txt
fi

exec "$VENV_DIR/bin/python" main.py "$@"
