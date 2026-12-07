#!/bin/bash
# (2026-10-23, 问题53) 统一模型配置来源：deploy.sh 生成 llm_env.sh，消灭各处硬编码 env。
source ~/partner_workspace/state/deploy/llm_env.sh 2>/dev/null || true

# Start shared workers for slot 0 and 1 with the ollama backend env.
PY=/home/os/miniconda3/bin/python
WS=~/partner_workspace
cd ~/partner
for slot in 0 1; do
  find ~/partner -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null
  # (2026-10-19) 幂等入口：start_worker_slot.sh 检查 slot 是否已在跑，避免双拉
  bash /home/os/partner_scripts/start_worker_slot.sh "$slot" \
    >> ~/partner_workspace/shared-$slot/worker.out.log 2>&1 &
  echo "worker slot $slot start requested (idempotent)"
done
sleep 4
ps aux | grep shared_worker | grep -v grep | awk '{print $2, $NF}'
