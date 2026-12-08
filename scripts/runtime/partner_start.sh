#!/usr/bin/env bash
# Start the Partner web console.
#
# Since 2026-12-08 the product is ONE process: the Flask web console serves the
# chat UI and also hosts the in-process EventFlow workers.  There is no
# separate runtime process (the old run_instance_native_runtime + shared_worker
# layout remains available as an optional fallback, see run_instance_native_runtime.py).
set -euo pipefail

ROOT="${PARTNER_ROOT:-$HOME/partner}"
WS="${PARTNER_WORKSPACE:-$HOME/partner_workspace}"
LOGS="$WS/logs"
PY="${PARTNER_PYTHON:-$HOME/miniconda3/envs/partner/bin/python}"
PORT="${PARTNER_PORT:-8765}"

mkdir -p "$LOGS"

if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
  echo "partner web already healthy on :$PORT"
  exit 0
fi

pkill -f "scripts/runtime/run_partner_web.py" 2>/dev/null || true
sleep 1

cd "$ROOT"
# PARTNER_OLLAMA_* env vars from the WSL era would override workspace/config/api.json.
env -u PARTNER_OLLAMA_BASE_URL -u PARTNER_OLLAMA_MODEL -u PARTNER_OLLAMA_TIMEOUT \
    -u PARTNER_OLLAMA_COGNITIVE_MODEL -u PARTNER_OLLAMA_ENABLE_THINKING \
    PYTHONPATH="$ROOT" nohup "$PY" scripts/runtime/run_partner_web.py \
    --workspace "$WS" >> "$LOGS/web_console.log" 2>&1 &

for _ in $(seq 1 45); do
  if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
    echo "partner web up: http://127.0.0.1:$PORT/  (log: $LOGS/web_console.log)"
    exit 0
  fi
  sleep 1
done

echo "partner web did not become healthy in 45s; last log lines:" >&2
tail -30 "$LOGS/web_console.log" >&2 || true
exit 1
