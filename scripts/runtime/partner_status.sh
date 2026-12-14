#!/usr/bin/env bash
# One-screen health report for the Partner product.
set -uo pipefail

ROOT="${PARTNER_ROOT:-$HOME/partner}"
WS="${PARTNER_WORKSPACE:-$HOME/partner_workspace}"
PORT="${PARTNER_PORT:-8765}"
PY="${PARTNER_PYTHON:-$HOME/miniconda3/envs/partner/bin/python}"

echo "== web console"
if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
  echo "  healthz: ok  -> http://127.0.0.1:$PORT/"
else
  echo "  healthz: DOWN ($PORT/healthz failed)"
fi
pgrep -af "scripts/runtime/run_partner_web.py" | sed 's/^/  /' \
  || echo "  web console not running"
echo "== executor"
EXEC_LINE=$(pgrep -af "scripts/runtime/run_executor.py" | head -1)
if [ -n "${EXEC_LINE:-}" ]; then
  echo "  running: $EXEC_LINE"
else
  echo "  executor not running"
fi
if pgrep -f "run_instance_native_runtime.py|run_shared_worker.py|partner.runtime.shared_worker" >/dev/null 2>&1; then
  echo "  warning: legacy supervisor/worker processes still running"
fi
echo "== feedback observer"
if pgrep -af "run_feedback_observer.py|partner.evolution.feedback_observer" | head -1; then :; else echo "  not running"; fi
echo "== evolution queue"
if pgrep -af "run_evolution_queue.py" | head -1; then :; else echo "  queue worker not running"; fi
"$PY" - "$WS" <<'PYSTATUS' 2>/dev/null || true
import sys
from partner.evolution.queue import snapshot
q = snapshot(sys.argv[1])
print("  running:", (q.get("running") or {}).get("text") or "-")
print("  queued:", len(q.get("pending") or []))
PYSTATUS
echo "== recent jobs"
"$PY" - "$WS" <<'PY' 2>/dev/null || echo "  (job index unreadable)"
import sys
from pathlib import Path
from partner.index.job_repository import init
repo = init(Path(sys.argv[1]))
try:
    rows = repo.list_records(limit=8)
except AttributeError:
    rows = []
for rec in rows:
    print("  ", rec.get("job_id"), rec.get("status"), rec.get("current_event_id", ""),
          rec.get("updated_at", ""))
if not rows:
    print("   (no jobs)")
PY
echo "== logs"
tail -3 "$WS/logs/web_console.log" 2>/dev/null | sed 's/^/  web: /' || true
tail -3 "$WS/logs/executor.log" 2>/dev/null | sed 's/^/  executor: /' || true
tail -3 "$WS/logs/runtime.log" 2>/dev/null | sed 's/^/  runtime(legacy): /' || true
