#!/bin/bash
# (2026-10-23, 问题53) 统一模型配置来源：deploy.sh 生成 llm_env.sh，消灭各处硬编码 env。
source ~/partner_workspace/state/deploy/llm_env.sh 2>/dev/null || true

echo "=== 杀掉所有 worker ==="
pkill -9 -f "partner.runtime.shared_worker" 2>/dev/null
sleep 3
ps aux | grep shared_worker | grep -v grep | wc -l
echo "=== 清 pyc ==="
find ~/partner -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null
echo "=== 启动新 worker slot0 ==="
PY=/home/os/miniconda3/bin/python
WS=~/partner_workspace
cd ~/partner
# (2026-10-19) 幂等入口：start_worker_slot.sh 检查 slot 是否已在跑，避免双拉
bash /home/os/partner_scripts/start_worker_slot.sh 0 >> "$WS/shared-0/worker.out.log" 2>&1 &
echo "worker slot0 start requested (idempotent)"
sleep 5
ps -eo pid,lstart | grep -v grep | grep -E "^[0-9]+" | tail -4
