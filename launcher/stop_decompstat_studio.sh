#!/usr/bin/env bash
set -euo pipefail
PORT="${1:-5071}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
if [ -x "$ROOT_DIR/.venv/bin/python" ]; then
  exec "$ROOT_DIR/.venv/bin/python" -m decompstat_studio.cli stop --host 127.0.0.1 --port "$PORT"
else
  exec decompstat-studio stop --host 127.0.0.1 --port "$PORT"
fi
