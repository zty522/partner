#!/usr/bin/env bash
# Boot / watchdog entry point for cron.
#
#   @reboot   ~/partner/scripts/runtime/partner_boot.sh >> ~/partner_workspace/logs/boot.log 2>&1
#   */2 * * * * ~/partner/scripts/runtime/partner_boot.sh >> ~/partner_workspace/logs/boot.log 2>&1
#
# Idempotent: if the web console is healthy it exits immediately; otherwise it
# restarts it (at most once per invocation).  This is the no-sudo substitute for
# a systemd unit on CPU-3 (systemctl --user is unavailable there).
set -uo pipefail

PORT="${PARTNER_PORT:-8765}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
  exit 0
fi

echo "[$(date -Is)] partner_boot: web console unhealthy, starting"
bash "$HERE/partner_start.sh"
