#!/bin/bash
# start_worker_slot.sh — 按槽位幂等拉起 shared_worker（deploy.sh 唯一入口）
# 用法: bash scripts/start_worker_slot.sh <slot-index>
set -euo pipefail
SLOT=${1:-0}
WS=~/partner_workspace
REPO=~/partner
PY=~/miniconda3/envs/partner/bin/python
INSTANCE_ID=$(printf '0%d' $((SLOT+1)))
if pgrep -f "shared_worker.*--slot-index $SLOT " > /dev/null 2>&1; then
  echo "slot $SLOT already running; skip"
  exit 0
fi
mkdir -p "$WS/shared-$SLOT"
cd "$REPO"
setsid nohup env PARTNER_RUNTIME_ROOT="$WS/state/runtime" PYTHONUTF8=1 \
  "$PY" -u -m partner.runtime.shared_worker --workspace "$WS" --slot-index "$SLOT" --instance-id "$INSTANCE_ID" \
  < /dev/null &
echo "slot $SLOT started pid=$!"
