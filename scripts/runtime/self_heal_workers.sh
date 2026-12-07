#!/bin/bash
# self_heal_workers.sh — per-slot worker self-heal (cron, every minute).
# Each of the 5 instance slots (0/1/2/3/5) is checked independently; a dead
# slot is restarted via the idempotent start_worker_slot.sh entry.  The
# autoscaler already restores slots to MIN_WORKERS=5 every cycle; this is the
# fallback that also covers the case where the autoscaler itself is dead.
# (2026-10-19) pyc 防线：cron 环境没有脚本里的 export，这里统一带上。
export PYTHONPYCACHEPREFIX="${PARTNER_PYCACHE_PREFIX:-/tmp/partner_pyc}"
for S in 0 1 2 3 5; do
  if ! pgrep -f "shared_worker.*--slot-index $S" > /dev/null 2>&1; then
    setsid nohup bash /home/os/partner_scripts/start_worker_slot.sh "$S" > /tmp/partner_worker${S}_heal.log 2>&1 < /dev/null &
    echo "healed slot $S"
  fi
done
