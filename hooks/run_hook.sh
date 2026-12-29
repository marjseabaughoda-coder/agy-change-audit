#!/usr/bin/env sh
set -eu

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
SCRIPT="$SCRIPT_DIR/../src/hook_handler.py"

if [ -n "${AGY_AUDIT_PYTHON:-}" ] && [ -x "$AGY_AUDIT_PYTHON" ]; then
  exec "$AGY_AUDIT_PYTHON" -X utf8 "$SCRIPT"
elif command -v python3 >/dev/null 2>&1; then
  exec python3 -X utf8 "$SCRIPT"
elif command -v python >/dev/null 2>&1; then
  exec python -X utf8 "$SCRIPT"
else
  printf '{}\n'
  exit 0
fi
