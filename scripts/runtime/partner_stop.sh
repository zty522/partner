#!/usr/bin/env bash
# Stop the Partner product: web console, worker supervisor and shared workers.
set -uo pipefail

for pattern in "scripts/runtime/run_partner_web.py" \
               "run_instance_native_runtime.py" \
               "scripts/runtime/run_shared_worker.py" \
               "partner.runtime.shared_worker"; do
  if pkill -f "$pattern" 2>/dev/null; then
    echo "stopped: $pattern"
  fi
done

sleep 2
leftover=0
for pattern in "scripts/runtime/run_partner_web.py" \
               "run_instance_native_runtime.py" \
               "scripts/runtime/run_shared_worker.py" \
               "partner.runtime.shared_worker"; do
  if pgrep -f "$pattern" >/dev/null 2>&1; then
    echo "warning: still running: $pattern" >&2
    leftover=1
  fi
done
if [ "$leftover" -ne 0 ]; then
  echo "force-killing leftovers" >&2
  pkill -9 -f "scripts/runtime/run_partner_web.py" 2>/dev/null || true
  pkill -9 -f "run_instance_native_runtime.py" 2>/dev/null || true
  pkill -9 -f "scripts/runtime/run_shared_worker.py" 2>/dev/null || true
  pkill -9 -f "partner.runtime.shared_worker" 2>/dev/null || true
fi
echo "partner stopped"
exit 0
