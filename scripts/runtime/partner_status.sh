#!/usr/bin/env bash
# One-screen health report for the Partner product.
set -uo pipefail

ROOT="${PARTNER_ROOT:-$HOME/partner}"
WS="${PARTNER_WORKSPACE:-$HOME/partner_workspace}"
PORT="${PARTNER_PORT:-8765}"
PY="${PARTNER_PYTHON:-$HOME/miniconda3/envs/partner/bin/python}"

echo "== web console"
if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
  echo "  healthz: ok  -> http://127.0.0.1:$PORT/  (workbench: /work)"
else
  echo "  healthz: DOWN ($PORT/healthz failed)"
fi
pgrep -af "scripts/runtime/run_partner_web.py" | sed 's/^/  /' \
  || echo "  web console not running"
echo "== job workers"
pgrep -af "run_instance_native_runtime.py" | sed 's/^/  supervisor: /' \
  || echo "  worker supervisor not running"
pgrep -af "run_shared_worker.py|partner.runtime.shared_worker" | sed 's/^/  worker: /' \
  || echo "  no shared worker process"
echo "== recent jobs"
"$PY" - "$WS" <<'PY' 2>/dev/null || echo "  (job index unreadable)"
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent) if False else "")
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
tail -3 "$WS/logs/runtime.log" 2>/dev/null | sed 's/^/  runtime: /' || true
