#!/usr/bin/env bash
# Stop the Partner web console (and any legacy external runtime processes).
set -uo pipefail

pkill -f "scripts/runtime/run_partner_web.py" 2>/dev/null && echo "stopped web console" || echo "web console not running"
# Legacy layout: optional external runtime + shared workers.
pkill -f "scripts/runtime/run_instance_native_runtime.py" 2>/dev/null && echo "stopped external runtime"
pkill -f "partner.runtime.shared_worker" 2>/dev/null && echo "stopped shared workers"
pkill -f "scripts/runtime/monitor_native_runtime.py" 2>/dev/null || true

sleep 1
if pgrep -f "scripts/runtime/run_partner_web.py" >/dev/null 2>&1; then
  echo "warning: web console still running" >&2
  exit 1
fi
exit 0
