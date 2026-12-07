#!/bin/bash
# smoke_e2e.sh — Partner 自动冒烟（不依赖 QQ）：直接写 inbox → 分类 → job → flow 推进
# 用法: bash scripts/smoke_e2e.sh "调研 2025-2026 年 AI Agent 自进化最新进展，重点看 arXiv，生成 PDF 报告"
# 前置: deploy.sh 已成功（readiness PASS）
set -uo pipefail
WS=~/partner_workspace
REPO=~/partner
PY=~/miniconda3/envs/partner/bin/python
TEXT="${1:-调研 2025-2026 年 AI Agent 自进化（Recursive Self-Improvement）最新进展，重点看 arXiv 论文，完成后生成 PDF 报告}"
T0=$(date +%s)
# 分类判定必须看增量：旧写法 grep 整份日志，重跑同一个提示词时会命中历史
# 行，[0 s] 就"分类完成"，冒烟假通过。
CLASSIFY_BASE=$(wc -l < "$WS/state/logs/message_classify.jsonl" 2>/dev/null || echo 0)
# 2026-11-05: 快照 T0 前已存在的 job 文件名。此前冒烟取"最新 mtime 的 job"，
# 若同时有别的 job 在跑（其 json 持续更新），会把它误认为本次冒烟新建的 job，
# 于是"job 创建/结束"验的是别人的 job —— 冒烟结论失去意义。
EXISTING_JOBS=$(ls -1 "$WS/state/application/jobs/" 2>/dev/null | tr '\n' '|')

# ---- 1. 写入 inbox（模拟 QQ 消息） ----
MID="smoke_$(date +%s)_$$"
MSG=$(cat <<JSON
{"msg_id":"$MID","channel":"qq","sender_id":"smoke_user","sender_name":"smoke","text":"$TEXT","attachments":[],"persona_hint":"01","received_at":"$(date -u +%Y-%m-%dT%H:%M:%S)"}
JSON
)
printf '%s\n' "$MSG" > "$WS/state/application/inbox/msg_$MID.json"
echo "== 已写入 inbox: $MID $(date '+%H:%M:%S') =="

# ---- 2. 轮询链路 ----
CLASSIFIED=0; JOB_CREATED=0; FLOW_ADV=0; FINISHED=0; STATUS=""
for i in $(seq 1 40); do
  ELAPSED=$(( $(date +%s) - T0 ))
  # 分类
  if [ "$CLASSIFIED" = "0" ] && tail -n +$((CLASSIFY_BASE + 1)) "$WS/state/logs/message_classify.jsonl" 2>/dev/null | grep -q "$TEXT"; then
    CLASSIFIED=1; echo "  [$ELAPSED s] ✓ 分类完成"
  fi
  # job 创建（新 job，mtime 在 T0 之后）
  if [ "$JOB_CREATED" = "0" ]; then
    NEWEST=""
    for _f in $(ls -t "$WS/state/application/jobs/"*.json 2>/dev/null); do
      case "|$EXISTING_JOBS" in
        *"|$(basename "$_f")|"*) continue ;;
      esac
      NEWEST="$_f"
      break
    done
    if [ -n "$NEWEST" ] && [ "$(stat -c %Y "$NEWEST")" -ge "$T0" ]; then
      JOB_CREATED=1; JOB_FILE=$NEWEST
      JID=$($PY -c "import json;print(json.load(open('$JOB_FILE',encoding='utf-8')).get('job_id',''))" 2>/dev/null)
      echo "  [$ELAPSED s] ✓ job 创建: $JID"
    fi
  fi
  # flow 推进（2026-11-05 修复：每轮都复查状态，否则 FLOW_ADV 置 1 后永远检测不到完成）
  if [ "$JOB_CREATED" = "1" ]; then
    FID=$($PY -c "import json;print(json.load(open('$JOB_FILE',encoding='utf-8')).get('flow_id',''))" 2>/dev/null)
    if [ -n "$FID" ] && [ -f "$WS/state/event_flows/$FID.json" ]; then
      FD=$($PY -c "
import json
d=json.load(open('$WS/state/event_flows/$FID.json',encoding='utf-8'))
ns=d.get('node_summaries') or {}
print(d.get('status'), len([k for k,v in ns.items() if (v.get('status') if isinstance(v,dict) else v)=='completed']))" 2>/dev/null)
      FSTAT=$(echo "$FD" | cut -d' ' -f1); FDONE=$(echo "$FD" | cut -d' ' -f2)
      if [ "$FSTAT" != "waiting" ] && [ "${FDONE:-0}" -ge 1 ]; then
        if [ "$FLOW_ADV" = "0" ]; then echo "  [$ELAPSED s] ✓ flow 推进: status=$FSTAT done=$FDONE"; fi
        FLOW_ADV=1
      fi
      if [ "$FSTAT" = "completed" ] || [ "$FSTAT" = "failed" ]; then
        FINISHED=1; STATUS=$FSTAT; echo "  [$ELAPSED s] ✓ flow 结束: $FSTAT"
        break
      fi
    fi
  fi
  sleep 15
done

# ---- 3. 结论 ----
echo "== 冒烟结果: 分类=$CLASSIFIED job=$JOB_CREATED flow推进=$FLOW_ADV 结束=$FINISHED($STATUS) 用时=$(( $(date +%s) - T0 ))s =="
[ "$JOB_CREATED" = "1" ]
