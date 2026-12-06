#!/bin/bash
# Serve the dashboard at http://localhost:8765 and open it in your browser.
#   ./mac/start.sh          only this Mac can open it
#   ./mac/start.sh --lan    phones and computers on your Wi-Fi can open it too
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${PORT:-8765}"
BIND=127.0.0.1
[ "${1:-}" = "--lan" ] && BIND=0.0.0.0
[ -s "$ROOT/site/data/trades.json" ] || "$ROOT/mac/update.sh"
if curl -s -o /dev/null "http://localhost:$PORT/"; then
  echo "The dashboard is already running at http://localhost:$PORT/"
  open "http://localhost:$PORT/"; exit 0
fi
echo "Dashboard: http://localhost:$PORT/"
[ "$BIND" = 0.0.0.0 ] && echo "On your Wi-Fi: http://$(scutil --get LocalHostName 2>/dev/null || hostname -s).local:$PORT/"
echo "Press Control-C to stop."
( sleep 1; open "http://localhost:$PORT/" ) &
PY="$ROOT/.venv/bin/python"; [ -x "$PY" ] || PY=python3
exec "$PY" -m http.server "$PORT" --bind "$BIND" --directory "$ROOT/site"
