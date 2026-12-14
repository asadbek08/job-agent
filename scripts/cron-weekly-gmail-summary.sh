#!/usr/bin/env bash
set -euo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_FILE="$AGENT_DIR/logs/weekly-gmail-summary.log"
LOCK_FILE="/tmp/linkedin-job-agent-sync.lock"
UID_NUM="$(id -u)"

export PATH="/usr/local/bin:/usr/bin:/bin:$HOME/.local/bin"
export DISPLAY="${DISPLAY:-:0}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$UID_NUM}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/$UID_NUM/bus}"

mkdir -p "$AGENT_DIR/logs"

{
  echo "============================================================"
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Starting weekly Gmail outcome sync & summary"
  flock -n 9 || { echo "Another sync run is already active; skipping."; exit 0; }
  "$AGENT_DIR/.venv/bin/python" -u "$AGENT_DIR/main.py" sync
  "$AGENT_DIR/.venv/bin/python" -u "$AGENT_DIR/main.py" summary
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Completed weekly Gmail outcome sync & summary"
} 9>"$LOCK_FILE" >> "$LOG_FILE" 2>&1
