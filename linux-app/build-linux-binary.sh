#!/usr/bin/env bash
# Builds a single self-contained Linux executable (`RemotePlus-Linux`) with PyInstaller
# so it runs on Linux Mint with ZERO Docker and ZERO Python required!
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
HOST_DIR="$ROOT_DIR/tv-box-host"
VENV_DIR="$HOST_DIR/.venv"

if [ ! -d "$VENV_DIR" ]; then
  python3 -m venv "$VENV_DIR"
fi

"$VENV_DIR/bin/pip" install --upgrade pip >/dev/null
"$VENV_DIR/bin/pip" install -r "$HOST_DIR/requirements.txt" pyinstaller

cd "$HOST_DIR"
"$VENV_DIR/bin/pyinstaller" \
  --noconfirm \
  --clean \
  --onefile \
  --name "RemotePlus-Linux" \
  --add-data "web_remote:web_remote" \
  --hidden-import "pynput.keyboard._xorg" \
  --hidden-import "pynput.mouse._xorg" \
  --hidden-import "uvicorn.logging" \
  --hidden-import "uvicorn.loops.auto" \
  --hidden-import "uvicorn.protocols.http.auto" \
  --hidden-import "uvicorn.protocols.websockets.auto" \
  --hidden-import "uvicorn.lifespan.on" \
  --hidden-import "zeroconf._utils.ipaddress" \
  --hidden-import "zeroconf._handlers.answers" \
  main.py

cp -f "$HOST_DIR/dist/RemotePlus-Linux" "$ROOT_DIR/RemotePlus-Linux"
chmod +x "$ROOT_DIR/RemotePlus-Linux"
echo ""
echo "Built standalone Linux binary: $ROOT_DIR/RemotePlus-Linux"
echo "Copy this single file to any Linux Mint laptop and run ./RemotePlus-Linux (no Docker or Python needed)!"
