#!/usr/bin/env bash
# Start the Partner product: web front end + one executor process.
#
#   web       : scripts/runtime/run_partner_web.py  (UI + API only; no Job execution)
#   executor  : scripts/runtime/run_executor.py     (one process, N concurrent workers;
#               N = config runtime.executor_concurrency or $PARTNER_EXECUTOR_CONCURRENCY, default 2)
#
# Restarting / closing the web console therefore never interrupts a running Job;
# restarting the executor never interrupts the web console.
set -euo pipefail

ROOT="${PARTNER_ROOT:-$HOME/partner}"
WS="${PARTNER_WORKSPACE:-$HOME/partner_workspace}"
LOGS="$WS/logs"
PY="${PARTNER_PYTHON:-$HOME/miniconda3/envs/partner/bin/python}"
PORT="${PARTNER_PORT:-8765}"

mkdir -p "$LOGS"
cd "$ROOT"

CLEAN_ENV=(env -u PARTNER_OLLAMA_BASE_URL -u PARTNER_OLLAMA_MODEL -u PARTNER_OLLAMA_TIMEOUT
           -u PARTNER_OLLAMA_COGNITIVE_MODEL -u PARTNER_OLLAMA_ENABLE_THINKING
           PARTNER_AUTO_LAB_RUNTIME="${PARTNER_AUTO_LAB_RUNTIME:-1}"
           PYTHONPATH="$ROOT")

start_web() {
  "${CLEAN_ENV[@]}" nohup "$PY" scripts/runtime/run_partner_web.py \
      --workspace "$WS" >> "$LOGS/web_console.log" 2>&1 &
}

start_observer() {
  if pgrep -f "run_feedback_observer.py|partner.evolution.feedback_observer" >/dev/null 2>&1; then
    echo "feedback observer already running"
    return 0
  fi
  "${CLEAN_ENV[@]}" nohup "$PY" scripts/runtime/run_feedback_observer.py \
      --workspace "$WS" --loop --interval 60 >> "$LOGS/feedback_observer.log" 2>&1 &
  sleep 1
  if pgrep -f "run_feedback_observer.py|partner.evolution.feedback_observer" >/dev/null 2>&1; then
    echo "feedback observer started (log: $LOGS/feedback_observer.log)"
  else
    echo "feedback observer did not start; last log lines:" >&2
    tail -20 "$LOGS/feedback_observer.log" >&2 || true
  fi
}

start_evolution_queue() {
  if pgrep -f "$PY scripts/runtime/run_evolution_queue.py" >/dev/null 2>&1; then
    echo "evolution queue already running"
    return 0
  fi
  "${CLEAN_ENV[@]}" nohup "$PY" scripts/runtime/run_evolution_queue.py \
      --workspace "$WS" --interval 2 >> "$LOGS/evolution_queue.log" 2>&1 &
  sleep 1
  if pgrep -f "$PY scripts/runtime/run_evolution_queue.py" >/dev/null 2>&1; then
    echo "evolution queue started (log: $LOGS/evolution_queue.log)"
  else
    echo "evolution queue did not start; last log lines:" >&2
    tail -20 "$LOGS/evolution_queue.log" >&2 || true
  fi
}

start_executor() {
  if pgrep -f "scripts/runtime/run_executor.py" >/dev/null 2>&1; then
    echo "executor already running"
    return 0
  fi
  "${CLEAN_ENV[@]}" nohup "$PY" scripts/runtime/run_executor.py \
      --workspace "$WS" >> "$LOGS/executor.log" 2>&1 &
  for _ in $(seq 1 20); do
    if pgrep -f "scripts/runtime/run_executor.py" >/dev/null 2>&1; then
      echo "executor started (1 process; log: $LOGS/executor.log)"
      return 0
    fi
    sleep 0.5
  done
  echo "executor did not start in 10s; last log lines:" >&2
  tail -20 "$LOGS/executor.log" >&2 || true
  return 1
}

if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
  echo "Partner web already healthy on :$PORT"
else
  pkill -f "scripts/runtime/run_partner_web.py" 2>/dev/null || true
  sleep 1
  start_web
  for _ in $(seq 1 45); do
    if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
  if ! curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
    echo "web console did not become healthy in 45s; last log lines:" >&2
    tail -30 "$LOGS/web_console.log" >&2 || true
    exit 1
  fi
  echo "Partner web up: http://127.0.0.1:$PORT/"
fi

start_executor
start_observer
start_evolution_queue
echo "== processes"
pgrep -af "scripts/runtime/run_partner_web.py" || true
pgrep -af "scripts/runtime/run_executor.py" || true
pgrep -af "run_feedback_observer.py|partner.evolution.feedback_observer" || true
pgrep -af "run_evolution_queue.py" || true
