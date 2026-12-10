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

echo "== web frontend tests (optional) =="
if command -v npm >/dev/null 2>&1 && [ -d partner/web/frontend_src/node_modules ]; then
  (cd partner/web/frontend_src && npm test --silent)
else
  echo "skip: npm or frontend node_modules unavailable"
fi

echo "== public RSI docs =="
"$PY" scripts/check_docs.py

echo "== benchmark (deterministic fast suite) =="
"$PY" benchmark/runners/run_suite.py --fast --out benchmark/.report

echo "== flow definitions (JSON is the single source) =="
"$PY" tools/export_flow_definitions.py --check

echo "== architecture =="
"$PY" scripts/check_architecture.py

echo "CI OK"
