#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
command -v vercel >/dev/null || { echo 'Install Vercel CLI with Board support' >&2; exit 1; }
dir="$(mktemp -d)"
port="$(python3 - <<'PY'
import socket
with socket.socket() as s:
    s.bind(('127.0.0.1',0));print(s.getsockname()[1])
PY
)"
# Isolate CLI claims as well as the throwaway Board database.
export XDG_CONFIG_HOME="$dir/config"
npm exec --yes --package=@vercel/board@0.88.0 -- vb serve --port "$port" --dir "$dir/board" --no-inspect --no-open > "$dir/board.log" 2>&1 &
pid=$!
cleanup(){ kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; rm -rf "$dir"; }
trap cleanup EXIT
export MEM_TEST_BOARD_URL="http://127.0.0.1:$port/api/board"
for _ in $(seq 1 40); do
  if grep -q 'serving a local board' "$dir/board.log"; then break; fi
  if ! kill -0 "$pid" 2>/dev/null; then cat "$dir/board.log"; exit 1; fi
  sleep 1
done
python3 tests/board_integration.py
