#!/bin/bash
# 独立启动 supervisor loop（避免 pkill 自匹配：模式用 [.] 正则技巧）
# 用法：start_supervisor.sh [instance]（默认 01，问题40 后每个实例可单独拉起）
INSTANCE="${1:-01}"
pkill -f 'supervisor_loop[.]sh' 2>/dev/null
sleep 1
cd ~/partner
nohup setsid bash scripts/supervisor_loop.sh "$INSTANCE" > ~/partner_workspace/state/logs/supervisor_loop_$INSTANCE.out 2>&1 < /dev/null &
disown
sleep 3
echo "=== loop processes (instance $INSTANCE) ==="
ps aux | grep 'supervisor_loop[.]sh' | grep -v grep
echo "=== python supervisor child ==="
ps aux | grep 'partner.runtime.supervisor' | grep -v grep
