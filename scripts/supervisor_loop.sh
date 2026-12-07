#!/bin/bash
# (2026-10-23, 问题53) 统一模型配置来源：deploy.sh 生成 llm_env.sh，消灭各处硬编码 env。
source ~/partner_workspace/state/deploy/llm_env.sh 2>/dev/null || true

# Outer-layer monitor loop: runs the one-shot supervisor scan every N seconds.
# 外层环 = 消息汇报(monitor_compose) + 监督(monitor_judge) + 自进化派发(_dispatch)。
set -u
WS=~/partner_workspace
PY=$HOME/miniconda3/envs/partner/bin/python
# (2026-10-19) 问题40：外层环按实例参数化——每个实例可拉起自己的监督环
# （--instance <实例号>），monitor 只汇报/监督自己的实例（实例隔离已在内层实现）。
INSTANCE="${1:-01}"
RECIPIENT="${PARTNER_MONITOR_RECIPIENT:-676D0B2809EDED9F5EC34912E2E38FD1}"
# (2026-10-21, 问题49-1) 扫描间隔 60→180s：27b CPU 推理一次 6-15 分钟，
# supervise judge/compose 每 60s 一轮实测会把 worker 的 LLM 调用饿死 30 分钟
# （job round_plan 排队）。3 分钟一轮 + skip judge（无新事件/无 running job）
# 已能大幅让出模型给 worker 执行。
INTERVAL="${PARTNER_MONITOR_INTERVAL:-180}"
# (2026-10-19) 监督 judge/compose 独立模型 qwen3.6:27b（与 worker 认知同模型）：
# ollama 对同模型 NUM_PARALLEL=2 并行推理、共享权重不占额外内存——监督请求不再
# 被 worker 的 27B 推理串行排队（此前 4b/8b 不同模型实测被 ollama 串行阻塞，
# 425-475s hard timeout 全部失败）。输入已裁剪至 ~2-3k 字，27B judge 约 2-3
# 分钟出 verdict，质量还高于小模型。qwen2.5 系模型文件损坏不可用。
cd ~/partner
while true; do
  "$PY" -m partner.runtime.supervisor \
    --workspace "$WS" --instance "$INSTANCE" --recipient "$RECIPIENT" \
    >> ~/partner_workspace/state/logs/supervisor_loop_$INSTANCE.log 2>&1
  echo "[supervisor_loop:$INSTANCE] scan done at $(date '+%F %T')" >> ~/partner_workspace/state/logs/supervisor_loop_$INSTANCE.log
  sleep "$INTERVAL"
done
