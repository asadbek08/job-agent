#!/usr/bin/env bash
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
"$DIR/.venv/bin/python" -u "$DIR/main.py" sync "$@"
