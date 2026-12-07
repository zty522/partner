#!/bin/bash
# Partner 服务器启动脚本（四川大学 <cluster-host>）
# 用法:
#   ./run_partner.sh            # 启动 default 实例
#   ./run_partner.sh 01         # 启动指定实例
#   ./run_partner.sh status     # 查看实例状态
# 前置: conda env partner (py3.10) 已建好；LLM provider 可达（见 check）
set -euo pipefail

HOME_DIR=~
PARTNER_DIR="$HOME_DIR/partner"
WORKSPACE="$HOME_DIR/partner_workspace"
PYTHON="$HOME_DIR/miniconda3/envs/partner/bin/python"
CONFIG="$WORKSPACE/config/partner_config.json"
INSTANCE_ID="${1:-default}"
LOG_DIR="$WORKSPACE/logs"

if [ "$INSTANCE_ID" = "status" ]; then
    "$PYTHON" -m partner status 2>&1 | head -40
    exit 0
fi

mkdir -p "$LOG_DIR"
cd "$PARTNER_DIR"

# 1) LLM provider 可达性检查（服务器默认不可达本地 WSL 网关，需先配好端点）
PROVIDER=$(grep -o '"provider"[[:space:]]*:[[:space:]]*"[^"]*"' "$CONFIG" | head -1 | sed 's/.*:"//;s/"$//')
echo "[check] provider = ${PROVIDER:-未配置}"
if [ -n "${PROVIDER:-}" ]; then
    if curl -sS -m 5 -o /dev/null -w '%{http_code}' "$PROVIDER/models" 2>/dev/null | grep -q '^2'; then
        echo "[check] LLM provider 可达 ✓"
    else
        echo "[warn] LLM provider 不可达——实例会启动但 job 无法调用模型"
        echo "       可安装 ollama 或修改 $CONFIG 的 provider 指向可用端点"
    fi
fi

# 2) 启动实例（后台，日志可跟踪）
if pgrep -f "python.* -m partner --instance-id $INSTANCE_ID " >/dev/null 2>&1; then
    echo "[start] 实例 $INSTANCE_ID 已在运行"
    exit 0
fi
nohup "$PYTHON" -m partner --instance-id "$INSTANCE_ID" --workspace "$WORKSPACE" \
    > "$LOG_DIR/partner_$INSTANCE_ID.log" 2>&1 &
echo "[start] 实例 $INSTANCE_ID 已启动 (pid $!)，日志: $LOG_DIR/partner_$INSTANCE_ID.log"
echo "[start] 查看日志: tail -f $LOG_DIR/partner_$INSTANCE_ID.log"
