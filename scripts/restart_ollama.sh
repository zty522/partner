#!/bin/bash
# (2026-10-23, 问题53) 统一模型配置来源：deploy.sh 生成 llm_env.sh，消灭各处硬编码 env。
source ~/partner_workspace/state/deploy/llm_env.sh 2>/dev/null || true

# 重启 partner 5 实例 + 5 workers（ollama 后端，qwen3.6:27b 结构化 / qwen3.6:27b 文本）
# setsid + </dev/null 保证进程不随 wsl 会话退出被杀
set -u
PY=/home/os/miniconda3/bin/python
ROOT=~/partner
WS=~/partner_workspace

# 先杀掉旧实例/worker
pkill -f 'partner --instance-id' 2>/dev/null
pkill -f 'partner.runtime.shared_worker' 2>/dev/null
sleep 2

# (2026-10-19) 部署纪律：WSL 挂载 NTFS 时 mtime 比较不可靠，旧 pyc 会被
# 复用导致新字段（如 cancelled_at）TypeError 崩溃。pyc 重定向到 /tmp，
# 并清掉所有旧 __pycache__。
export PYTHONPYCACHEPREFIX="${PARTNER_PYCACHE_PREFIX:-/tmp/partner_pyc}"
find $ROOT -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null
rm -rf /tmp/partner_pyc 2>/dev/null

for I in 01 02 03 04 05; do
  LOG=$WS/instances/$I/instance.out.log
  cd $ROOT && setsid $PY -m partner --instance-id $I --workspace $WS/instances/$I >> $LOG 2>&1 < /dev/null &
  echo "started instance $I"
done

# workers（slot 0/1/2/3/5，对应 5 实例）——幂等入口，避免双拉。
# 注意：不要用 ( ... & ) 子 shell 包 setsid——实测该写法在 WSL 下会让
# worker 进程丢失（无日志无进程）；用与实例循环一致的无子 shell 写法。
for S in 0 1 2 3 5; do
  setsid bash /home/os/partner_scripts/start_worker_slot.sh $S >> $WS/shared-$S/worker.out.log 2>&1 < /dev/null &
  sleep 1
  echo "worker slot $S start requested (idempotent)"
done

sleep 20
echo "=== Bot ready check ==="
for I in 01 02 03 04 05; do
  if grep -q 'Bot ready' $WS/instances/$I/instance.out.log 2>/dev/null; then
    echo "instance $I: READY"
  else
    echo "instance $I: NOT READY (tail: $(tail -3 $WS/instances/$I/instance.out.log | tr '\n' ' '))"
  fi
done
