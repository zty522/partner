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
set +e
"$PY" -m pytest tests -q > /tmp/ci_pytest.log 2>&1
PYTEST_RC=$?
set -e
tail -60 /tmp/ci_pytest.log
if [ "$PYTEST_RC" -ne 0 ]; then
  # Surface the failing lines as GitHub annotations so the cause is visible
  # on the Actions page without needing the raw job log.
  grep -E '^(FAILED|ERROR|E   |.*Error:|.*assert)' /tmp/ci_pytest.log | head -8 | while IFS= read -r line; do
    clean="$(printf '%s' "$line" | tr -d '\r' | tr '\n' ' ' | cut -c1-240)"
    echo "::error title=pytest-${PYTEST_RC}::$clean"
  done
  exit "$PYTEST_RC"
fi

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

echo "== agent_benchmark report bridge (optional) =="
AGENT_BENCHMARK_ROOT="${PARTNER_AGENT_BENCHMARK_DIR:-$HOME/agent_benchmark}"
if [ -d "$AGENT_BENCHMARK_ROOT/results" ]; then
  if ! "$PY" benchmark/rsi/agent_benchmark.py --root "$AGENT_BENCHMARK_ROOT" \
      --out benchmark/.report/agent_benchmark.json --name partner; then
    if [ "${PARTNER_AGENT_BENCHMARK_STRICT:-0}" = "1" ]; then
      echo "agent_benchmark gate failed (strict)" >&2
      exit 1
    fi
    echo "agent_benchmark gate not strict; report written for review" >&2
  fi
else
  echo "skip: no $AGENT_BENCHMARK_ROOT/results (external benchmark not installed)"
fi

echo "== flow definitions (JSON is the single source) =="
"$PY" tools/export_flow_definitions.py --check

echo "== RSI field wiring =="
"$PY" scripts/check_field_wiring.py

echo "== protected files =="
"$PY" scripts/check_protected_files.py --base "${PARTNER_PROTECTED_BASE:-HEAD~1}"

echo "== review boundaries =="
"$PY" scripts/check_review_boundaries.py

echo "== architecture =="
"$PY" scripts/check_architecture.py

echo "CI OK"
