#!/usr/bin/env bash
set -euo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_FILE="$AGENT_DIR/logs/daily-apply.log"
STAMP_FILE="$AGENT_DIR/logs/.daily-apply-done"
PAUSED_FILE="$AGENT_DIR/logs/.daily-apply-paused"
LOCK_FILE="/tmp/linkedin-job-agent-apply.lock"
UID_NUM="$(id -u)"
TODAY="$(date '+%Y-%m-%d')"
HHMM="$(date '+%H%M')"
FORCE=0

if [[ "${1:-}" == "--force" ]]; then
  FORCE=1
fi

unset LD_LIBRARY_PATH || true
export PATH="/usr/local/bin:/usr/bin:/bin:$HOME/.local/bin"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$UID_NUM}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/$UID_NUM/bus}"

# Import live desktop session variables (DISPLAY, WAYLAND_DISPLAY, XAUTHORITY, XDG_SESSION_TYPE)
# from the user's systemd manager so headed Chromium works cleanly from cron after every login/reboot.
if command -v systemctl >/dev/null 2>&1 && [[ -S "$XDG_RUNTIME_DIR/bus" ]]; then
  while IFS='=' read -r k v; do
    case "$k" in
      DISPLAY|WAYLAND_DISPLAY|XAUTHORITY|XDG_SESSION_TYPE)
        if [[ -z "${!k:-}" && -n "$v" ]]; then
          export "$k=$v"
        fi
        ;;
    esac
  done < <(systemctl --user show-environment 2>/dev/null || true)
fi

export DISPLAY="${DISPLAY:-:0}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"

# Fallback for GNOME/Mutter XWayland cookie if not exported by systemd
if [[ -z "${XAUTHORITY:-}" || ! -r "${XAUTHORITY:-}" ]]; then
  LATEST_XAUTH="$(ls -t "$XDG_RUNTIME_DIR"/.mutter-Xwaylandauth.* 2>/dev/null | head -n 1 || true)"
  if [[ -n "$LATEST_XAUTH" && -r "$LATEST_XAUTH" ]]; then
    export XAUTHORITY="$LATEST_XAUTH"
  elif [[ -r "$HOME/.Xauthority" ]]; then
    export XAUTHORITY="$HOME/.Xauthority"
  fi
fi

mkdir -p "$AGENT_DIR/logs"

if [[ "$FORCE" -ne 1 ]]; then
  if [[ -f "$STAMP_FILE" ]] && [[ "$(<"$STAMP_FILE")" == "$TODAY" ]]; then
    exit 0
  fi
  if [[ -f "$PAUSED_FILE" ]] && [[ "$(<"$PAUSED_FILE")" == "$TODAY" ]]; then
    exit 0
  fi
  if [[ "$((10#$HHMM))" -lt 930 ]]; then
    exit 0
  fi
  if [[ ! -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]] && [[ ! -S "/tmp/.X11-unix/X0" ]]; then
    exit 0
  fi
  if [[ -z "${XAUTHORITY:-}" || ! -r "${XAUTHORITY:-}" ]]; then
    exit 0
  fi
  if ! ip route show default 2>/dev/null | grep -q . || ! getent hosts www.linkedin.com >/dev/null 2>&1; then
    exit 0
  fi
fi

{
  flock -n 9 || {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Another apply run is already active; skipping."
    exit 0
  }

  if [[ "$FORCE" -ne 1 ]] && [[ -f "$STAMP_FILE" ]] && [[ "$(<"$STAMP_FILE")" == "$TODAY" ]]; then
    exit 0
  fi

  echo "============================================================"
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Starting scheduled daily auto-apply (DISPLAY=$DISPLAY XAUTHORITY=${XAUTHORITY:-unset})"

  set +e
  "$AGENT_DIR/.venv/bin/python" -u "$AGENT_DIR/main.py" run --auto-submit
  rc=$?
  set -e

  if [[ $rc -eq 0 ]]; then
    "$AGENT_DIR/.venv/bin/python" -u "$AGENT_DIR/main.py" apply-queue --external-only --auto-submit --headless || true
    printf '%s\n' "$TODAY" > "$STAMP_FILE"
    rm -f "$PAUSED_FILE"
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Completed scheduled daily auto-apply (marked $TODAY done)"
  elif [[ $rc -eq 3 ]]; then
    printf '%s\n' "$TODAY" > "$PAUSED_FILE"
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Paused due to LinkedIn security challenge (exit 3); skipping retries today"
    exit $rc
  else
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Daily auto-apply failed with exit code $rc; will retry on next check"
    exit $rc
  fi
} 9>"$LOCK_FILE" >> "$LOG_FILE" 2>&1
