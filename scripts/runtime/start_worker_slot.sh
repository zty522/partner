#!/bin/bash
# usage: start_worker_slot.sh <N>  — idempotent: skip if slot already running.
# (2026-10-19) Single-launch discipline: worker slots are started ONLY through
# this entry (worker_autoscaler and manual restart scripts alike).  A slot that
# is already alive is never double-started; to force a restart, kill the slot
# first (e.g. cleanup_restart.sh) and then call this again.
N="${1:?usage: start_worker_slot.sh <N>}"
if pgrep -f "shared_worker.*--slot-index $N" > /dev/null 2>&1; then
  echo "slot $N already running; skip (idempotent)"
  exit 0
fi
cd ~/partner
# (2026-10-19) drvfs pyc 陈旧防线：/mnt/e 上 __pycache__ 的 mtime 比较不可靠，
# 旧 pyc 会被复用导致新字段（如 cancelled_at）TypeError 崩溃。把 pyc 重定向到
# WSL 原生 /tmp，彻底绕开 drvfs 缓存。
export PYTHONPYCACHEPREFIX="${PARTNER_PYCACHE_PREFIX:-/tmp/partner_pyc}"
# (2026-10-25 问题83m) worker 日志块缓冲导致审计日志不落盘（fd 指向
# worker.out.log 但文件 mtime 不动，问题排查时看不到 cont-decision 等轨迹）。
# 强制无缓冲，日志实时可见。
export PYTHONUNBUFFERED=1
exec /home/os/miniconda3/bin/python -u -m partner.runtime.shared_worker --workspace ~/partner_workspace --slot-index "$N"
