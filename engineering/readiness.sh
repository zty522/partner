#!/bin/bash
# readiness.sh — Partner 部署就绪检查（deploy 后 / 故障排查统一入口）
# 用法: bash scripts/readiness.sh [--json]
# 检查: ollama 可达+模型 / config 单一来源 / worker 6槽 / 实例01(线程+ready+新鲜度)
#       supervisor 环 / 代码新鲜度(进程启动 vs 最近deploy) / inbox 堆积
set -uo pipefail
WS=~/partner_workspace
REPO=~/partner
PY=~/miniconda3/envs/partner/bin/python
DEPLOY_TIME_FILE=$WS/state/deploy/deploy_time.txt
DEPLOY_HASH_FILE=$WS/state/deploy/code_hash.txt
JSON=${1:-}
PASS=0; FAIL=0
ok()   { PASS=$((PASS+1));  printf '[PASS] %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1));  printf '[FAIL] %s\n' "$1"; }
warn() { printf '[WARN] %s\n' "$1"; }

# config 单一来源（提前解析，供各检查段引用）
BACKEND=$($PY -c "import json;print(json.load(open('$WS/config/partner_config.json'))['agent']['backend'])" 2>/dev/null)
LLM_BACKEND=$($PY -c "import json;print(json.load(open('$WS/config/api.json')).get('llm_backend') or ('direct' if json.load(open('$WS/config/api.json')).get('default_provider') else 'ollama'))" 2>/dev/null)

# ---------- 1. ollama 服务与模型（direct 后端下仅提示，不阻断） ----------
if [ "$LLM_BACKEND" != "direct" ]; then
  if curl -s -m 5 http://<ip>:11434/api/tags > /tmp/readiness_tags.json 2>/dev/null; then
    ok "ollama 可达 (<ip>:11434)"
    MODEL_LIST=$($PY -c "import json;d=json.load(open('$WS/config/api.json'));o=d.get('ollama') or {};print((o.get('model') or '')+' '+(o.get('vision_model') or ''))") 2>/dev/null
  for m in $MODEL_LIST; do
      if grep -q "\"$m\"" /tmp/readiness_tags.json; then ok "模型在: $m"; else bad "模型缺失: $m"; fi
    done
  else
    bad "ollama 不可达 (Windows 侧 ollama.exe 未运行?)"
  fi
else
  warn "后端=direct，跳过 ollama 可达性检查（本地 ollama 未使用）"
fi

# ---------- 2. config 单一来源 ----------
# (2026-10-25) 后端可自由切换（ollama_lite 本地 / direct 云 API），不再硬编码
# 期望值；只要求 agent.backend 与 api.json 的 llm_backend 语义一致。
if [ "$BACKEND" = "direct" ] && [ "$LLM_BACKEND" = "direct" ]; then
  _PROV=$("$PY" -c "import json; d=json.load(open('$WS/config/api.json')); print(d.get('default_provider') or 'direct')" 2>/dev/null || echo direct)
  ok "后端=direct (云 API, provider=$_PROV)";
elif [ "$BACKEND" = "ollama_lite" ] && [ "$LLM_BACKEND" = "ollama" ]; then ok "后端=ollama_lite (本地)";
else bad "后端不一致: partner_config agent.backend=$BACKEND, api.json llm_backend=$LLM_BACKEND"; fi

# ---------- 3. worker 槽位（兼容资源治理动态压缩） ----------
SLOTS=$(pgrep -af 'partner.runtime.shared_worker' | grep -oE 'slot-index [0-9]+' | awk '{print $2}' | sort -n | tr '\n' ' ')
WCOUNT=$(pgrep -f 'partner.runtime.shared_worker' | wc -l)
# 治理（resource_governor）按 demand 动态伸缩：无 job 时压到最低保障 1
# （问题60：worker 数与 job 匹配，防空转抢锁），有 job 时按队列自动补齐。
if [ "$WCOUNT" -ge 1 ]; then ok "worker 数量=$WCOUNT (slots: $SLOTS) ≥可服务下限 1"; else bad "worker 数量=$WCOUNT (应≥1)"; fi

# ---------- 4. 实例 01 ----------
IPID=$(pgrep -f 'partner --instance-id 01' | head -1)
if [ -n "$IPID" ]; then
  ok "实例01 进程存活 pid=$IPID"
  THREADS=$(ls /proc/$IPID/task 2>/dev/null | wc -l)
  if [ "$THREADS" -ge 4 ]; then ok "实例01 线程数=$THREADS"; else bad "实例01 线程数=$THREADS (疑似缺 message-agent)"; fi
  if grep -q .Bot ready. /tmp/partner01_boot.log 2>/dev/null; then ok "实例01 Bot ready (boot log)"; else bad "实例01 boot log 无 Bot ready"; fi
  DELIVERY=$($PY -c "
import json
try:
    d=json.load(open('$WS/instances/01/state/qq_delivery_state.json',encoding='utf-8'))
    print('ready' if d.get('delivery_ready') else d.get('status'))
except Exception: print('missing')" 2>/dev/null)
  if [ "$DELIVERY" = "ready" ]; then ok "实例01 delivery_ready=true"; else bad "实例01 delivery=$DELIVERY"; fi
else
  bad "实例01 进程不存在"
fi

# ---------- 5. supervisor（外层环 = 常驻 loop 脚本；python 扫描是周期短命的，
#             readiness 查 loop 进程避免 sleep 窗口竞态） ----------
SPID=$(pgrep -f 'supervisor_loop.sh' | head -1)
if [ -n "$SPID" ]; then
  ok "supervisor loop 存活 pid=$SPID"
else
  bad "supervisor(instance 01) 不存在"
fi

# ---------- 6. 代码新鲜度：关键进程启动时间 vs 最近 deploy ----------
if [ -f "$DEPLOY_TIME_FILE" ]; then
  DT=$(cat "$DEPLOY_TIME_FILE")
  # 实例 01
  if [ -n "${IPID:-}" ]; then
    ET=$(ps -o lstart= -p "$IPID" 2>/dev/null)
    if [ -n "$ET" ]; then
      ETS=$(date -d "$ET" +%s); DTS=$(date -d "$DT" +%s)
      if [ "$ETS" -ge "$DTS" ]; then ok "实例01 启动时间 >= 最近deploy ($DT)"; else bad "实例01 启动早于最近deploy → 旧代码进程!"; fi
    fi
  fi
else
  warn "无 deploy 时间戳（尚未执行过 deploy.sh）→ 代码新鲜度不可判"
fi

# ---------- 7. inbox 堆积 ----------
PENDING=$($PY -c "
import sys; sys.path.insert(0,'$REPO')
from partner.messaging import read_pending
n=len(read_pending('$WS'))
print(n)" 2>/dev/null)
if [ "$PENDING" = "0" ]; then ok "全局 inbox 无积压"; else warn "全局 inbox 有 $PENDING 条待处理（注意是否已消费）"; fi

# ---------- 8. 运行推进检测（问题49-3：进程活着≠在干活） ----------
$PY - <<'PYEOF' > /tmp/readiness_stall.txt 2>&1
import glob, json, os, time
ws = '~/partner_workspace'
live = []
for f in glob.glob(ws + '/state/application/jobs/*.json'):
    try:
        d = json.load(open(f, encoding='utf-8'))
        if d.get('status') in ('queued', 'dispatched', 'running'):
            live.append(d.get('job_id', f))
    except Exception:
        pass
if not live:
    print('NO_ACTIVE_JOB')
else:
    ledger = ws + '/state/logs/ollama_lite_chat.jsonl'
    if os.path.exists(ledger):
        mt = os.path.getmtime(ledger)
        age = time.time() - mt
        if age > 900:
            print(f'STALL last_llm_call={int(age)}s_ago jobs={len(live)}')
        else:
            print(f'OK last_llm_call={int(age)}s_ago jobs={len(live)}')
    else:
        print(f'NO_LEDGER jobs={len(live)}')
PYEOF
STALL=$(cat /tmp/readiness_stall.txt)
case "$STALL" in
  OK*) ok "运行推进正常: $STALL" ;;
  NO_ACTIVE_JOB) ok "无活跃 job（空闲）" ;;
  STALL*) bad "疑似卡死: $STALL（有活 job 但 >15 分钟无 LLM 调用，见 temp.md 问题49）" ;;
  *) warn "运行推进检查异常: $STALL" ;;
esac

echo "---- readiness: $PASS pass, $FAIL fail ----"
[ "$FAIL" -eq 0 ]
