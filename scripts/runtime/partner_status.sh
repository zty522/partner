#!/usr/bin/env bash
# One-line health report for the Partner web console.
set -uo pipefail

ROOT="${PARTNER_ROOT:-$HOME/partner}"
WS="${PARTNER_WORKSPACE:-$HOME/partner_workspace}"
PORT="${PARTNER_PORT:-8765}"

echo "== partner web"
if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
  echo "  healthz: ok (http://127.0.0.1:$PORT/)"
else
  echo "  healthz: DOWN (http://127.0.0.1:$PORT/healthz failed)"
fi
echo "== processes"
pgrep -af "scripts/runtime/run_partner_web.py" | sed 's/^/  /' || echo "  web console not running"
pgrep -af "run_instance_native_runtime.py" | sed 's/^/  legacy runtime: /' || true
pgrep -af "partner.runtime.shared_worker" | sed 's/^/  legacy worker: /' || true
echo "== recent jobs"
"${PARTNER_PYTHON:-$HOME/miniconda3/envs/partner/bin/python}" - "$WS" <<'PY' 2>/dev/null || echo "  (job index unreadable)"
import sys
from pathlib import Path
from partner.index.job_repository import init
repo = init(Path(sys.argv[1]))
rows = []
for rec in (repo.list_records(limit=5) if hasattr(repo, "list_records") else []):
    rows.append(rec)
for rec in rows:
    print("  ", rec.get("job_id"), rec.get("status"), rec.get("updated_at", ""))
if not rows:
    print("   (no jobs)")
PY
echo "== log tail"
tail -3 "$WS/logs/web_console.log" 2>/dev/null | sed 's/^/  /' || echo "  (no log)"
