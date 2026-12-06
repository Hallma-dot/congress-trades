#!/bin/bash
# Check for new filings and refresh site/data. Shows a Mac notification when new trades arrive.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY=python3
[ -s "$ROOT/.sec-contact" ] && export SEC_CONTACT="$(head -n 1 "$ROOT/.sec-contact")"
out=$("$PY" "$ROOT/pipeline/update.py" --config "$ROOT/pipeline/investors.json" --data-dir "$ROOT/site/data")
code=$?
echo "$(date '+%Y-%m-%d %H:%M') $out"
new=$(printf '%s\n' "$out" | tail -n 1 | "$PY" -c 'import sys, json; print(json.load(sys.stdin).get("new_trades", 0))' 2>/dev/null || echo 0)
if [ "${new:-0}" -gt 0 ] 2>/dev/null && command -v osascript >/dev/null; then
  osascript -e "display notification \"$new new trade(s) disclosed.\" with title \"Congress Trades\"" >/dev/null 2>&1 || true
fi
exit $code
