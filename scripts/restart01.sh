#!/bin/bash
# (2026-10-23, 问题53) 统一模型配置来源：deploy.sh 生成 llm_env.sh，消灭各处硬编码 env。
source ~/partner_workspace/state/deploy/llm_env.sh 2>/dev/null || true
export PARTNER_RUNTIME_ROOT=~/partner_workspace/state/runtime

# partner instance 01 self-heal (web console) — crontab 每分钟检查拉起
# (2026-10-21) 改幂等直启：不再 pkill+exec（会误杀/竞态），已在跑直接跳过；
# 拉起用 setsid nohup 直连 python，日志统一到 /tmp/partner01_boot.log
if pgrep -f 'partner --instance-id 01' > /dev/null 2>&1; then
  exit 0
fi
cd ~/partner
export PYTHONPYCACHEPREFIX=/tmp/partner_pyc
setsid nohup ~/miniconda3/envs/partner/bin/python -m partner --instance-id 01 --workspace ~/partner_workspace/instances/01 \
  >> /tmp/partner01_boot.log 2>&1 < /dev/null &
echo "instance01 started pid=$! $(date '+%H:%M:%S')" >> /tmp/partner01_heal.log
