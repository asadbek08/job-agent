#!/usr/bin/env bash
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8765}"
exec "$DIR/.venv/bin/python" -u "$DIR/main.py" ui --host "$HOST" --port "$PORT" "$@"
