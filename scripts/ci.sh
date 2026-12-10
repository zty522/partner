#!/bin/bash
# Local CI for partner (Phase 0). Run before every commit.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD"
PY="${PY:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  for candidate in "$HOME/miniconda3/envs/partner/bin/python" "$HOME/miniconda3/bin/python3"; do
    if [ -x "$candidate" ]; then PY="$candidate"; break; fi
  done
fi
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "CI: no python interpreter found (set PY=/path/to/python)" >&2
  exit 2
fi

echo "== compileall =="
"$PY" -m compileall -q partner tools scripts

echo "== tests =="
"$PY" -m pytest tests -q

echo "== flow definitions (JSON is the single source) =="
"$PY" tools/export_flow_definitions.py --check

echo "== architecture =="
"$PY" scripts/check_architecture.py

echo "CI OK"
