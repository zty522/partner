#!/bin/bash
# start_worker.sh — idempotent slot-0 worker start (used by partner_boot.sh).
if pgrep -f "shared_worker.*--slot-index 0" > /dev/null 2>&1; then
  echo "slot 0 already running; skip (idempotent)"
  exit 0
fi
cd ~/partner
# (2026-10-19) drvfs pyc 陈旧防线：pyc 重定向到 WSL 原生 /tmp。
export PYTHONPYCACHEPREFIX="${PARTNER_PYCACHE_PREFIX:-/tmp/partner_pyc}"
exec /home/os/miniconda3/bin/python -m partner.runtime.shared_worker --workspace ~/partner_workspace --slot-index 0
