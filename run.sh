#!/bin/bash
# Run the 7naka Tube download server locally (or on any Linux box).
# Usage:  NAKA_TOKEN=my-secret ./run.sh
#         PORT=8080 NAKA_TOKEN=my-secret ./run.sh
set -e
cd "$(dirname "$0")"
export PYTHONPATH="${PYTHONPATH:-}"
if ! python3 -c "import yt_dlp" 2>/dev/null; then
  echo "Installing yt-dlp (pip --user)..."
  python3 -m pip install --user --break-system-packages -q yt-dlp
  export PYTHONPATH="$HOME/.local/lib/python3.12/site-packages:$PYTHONPATH"
fi
if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "ERROR: ffmpeg not found. Install it first (apt install ffmpeg / brew install ffmpeg)." >&2
  exit 1
fi
exec python3 server.py
