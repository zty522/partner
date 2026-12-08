#!/bin/bash
# Local CI for partner (Phase 0). Run before every commit.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD"
PY="${PY:-python3}"

echo "== compileall =="
"$PY" -m compileall -q partner tools scripts

echo "== tests =="
"$PY" -m pytest tests -q

echo "== architecture =="
"$PY" scripts/check_architecture.py

echo "CI OK"
