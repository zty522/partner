#!/usr/bin/env bash
# Stop the Partner product: web console and the executor process,
# plus any legacy supervisor / worker processes left over from older installs.
set -uo pipefail

patterns=("scripts/runtime/run_partner_web.py" \
          "scripts/runtime/run_executor.py" \
          "run_instance_native_runtime.py" \
          "scripts/runtime/run_shared_worker.py" \
          "partner.runtime.shared_worker" \
          "partner.evolution.feedback_observer" \
          "scripts/runtime/run_feedback_observer.py" \
          "scripts/runtime/run_evolution_queue.py")

for pattern in "${patterns[@]}"; do
  if pkill -f "$pattern" 2>/dev/null; then
    echo "stopped: $pattern"
  fi
done

sleep 2
leftover=0
for pattern in "${patterns[@]}"; do
  if pgrep -f "$pattern" >/dev/null 2>&1; then
    echo "warning: still running: $pattern" >&2
    leftover=1
  fi
done
if [ "$leftover" -ne 0 ]; then
  echo "force-killing leftovers" >&2
  for pattern in "${patterns[@]}"; do
    pkill -9 -f "$pattern" 2>/dev/null || true
  done
fi
echo "partner stopped"
exit 0
