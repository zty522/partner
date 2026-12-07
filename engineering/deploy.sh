#!/bin/bash
# deploy.sh — Partner 单一部署入口（改码后必须走这里，禁止手工拼凑重启）
# 流程: 清pyc → 全量 py_compile → import 冒烟 → 记录代码hash → 停旧worker/取消running job
#       → 拉起6 worker(带ollama env) → 幂等重启实例01 → 拉起supervisor → readiness 全查
# 用法: bash scripts/deploy.sh
set -euo pipefail
WS=~/partner_workspace
REPO=~/partner
PY=~/miniconda3/envs/partner/bin/python
DEPLOY_DIR=$WS/state/deploy
mkdir -p "$DEPLOY_DIR"

echo "== [1/7] 清理 pyc 缓存 =="
rm -rf /tmp/partner_pyc
mkdir -p /tmp/partner_pyc
# (2026-10-22) 同步清理：drvfs 删除慢但必须等它完成，否则 py_compile 与 rm
# 竞争（"pyc is a non-regular file"）。慢可接受——deploy 本就 1 分钟级。
find "$REPO" -name '__pycache__' -type d -prune -exec rm -rf {} + > /dev/null 2>&1 || true
echo "pyc cleared (sync)"

echo "== [2/7] 全量 py_compile =="
(cd "$REPO" && find partner shells -name '*.py' -print0 | xargs -0 "$PY" -m py_compile)
echo "compile OK"

echo "== [3/7] import 冒烟（关键模块可加载） =="
(cd "$REPO" && PYTHONPYCACHEPREFIX=/tmp/partner_pyc "$PY" - <<'PYEOF'
import importlib, sys
mods = [
    'partner.adapters.adapter',
    'partner.messaging.message_agent',
    'partner.messaging.inbox',
    'partner.runtime.shared_worker',
    'partner.runtime.supervisor',
    'partner.runtime.instance_host',
    'partner.application.service',
    'partner.events.active_learning',
    'shells.frontend.qq_bot.qq_official_bridge',
]
for m in mods:
    importlib.import_module(m)
print('import OK:', len(mods), 'modules')
PYEOF
)

echo "== [4/7] 记录代码 hash =="
HASH=$(cd "$REPO" && find partner shells -name '*.py' | sort | xargs sha256sum 2>/dev/null | sha256sum | cut -d' ' -f1)
echo "$HASH" > "$DEPLOY_DIR/code_hash.txt"
NOW=$(date '+%Y-%m-%d %H:%M:%S')
echo "$NOW" > "$DEPLOY_DIR/deploy_time.txt"
echo "hash=$HASH time=$NOW"

echo "== [5/7] 停旧 worker + 取消 running job =="
bash "$REPO/scripts/cleanup_restart.sh" > /tmp/deploy_cleanup.log 2>&1 || true
sleep 2

echo "== [6/7] 按依赖序拉起: worker(6槽) → 实例01 → supervisor =="
# (2026-10-23, 问题53) 模型配置零硬编码：唯一权威 = config/api.json ollama 块。
# 切换模型/后端只需改 api.json → 重跑 deploy → 全链路（worker/实例/监督/自愈）
# 自动生效。deploy 只负责"装配"：从 api.json 读值 → export env → 生成快照文件。
_LLM_BACKEND=$($PY -c "import json,sys; d=json.load(open('$WS/config/api.json')); print(d.get('llm_backend') or ('direct' if d.get('default_provider') else 'ollama'))" 2>/dev/null || echo ollama)
if [ "$_LLM_BACKEND" = "direct" ]; then
  # (2026-10-25) direct（云 API）后端：不注入任何 ollama env。此前 deploy
  # 无条件装配 ollama env（含 base_url 默认值兜底），重启后 MessageAgent 的
  # adapter 工厂因此创建 OllamaLiteAdapter，classify 去调本地 ollama 拿回
  # 占位符 __PARTNER_AGENT_STILL_RUNNING_OR_UNAVAILABLE__，用户只看到假
  # "收到"——配置污染是"切换后仍有 ollama 调用"的根因。
  export PARTNER_OLLAMA_MODEL=""
  export PARTNER_OLLAMA_TEXT_MODEL=""
  export PARTNER_OLLAMA_EXECUTE_MODEL=""
  export PARTNER_OLLAMA_VISION_MODEL=""
  export PARTNER_OLLAMA_BASE_URL=""
  export PARTNER_OLLAMA_MAX_INPUT_CHARS="30000"
  export PARTNER_OLLAMA_NUM_CTX="16384"
  export PARTNER_OLLAMA_KEEP_ALIVE="30m"
  export PARTNER_OLLAMA_LITE_TIMEOUT_SEC="300"
  export PARTNER_OLLAMA_DEEP_TIMEOUT_SEC="2400"
  echo "backend=direct: ollama env 已置空（云 API 模式）"
else
_JSON=$($PY -c "import json,sys; d=json.load(open('$WS/config/api.json')); print(json.dumps(d.get('ollama') or {}))" 2>/dev/null || echo "{}")
export PARTNER_OLLAMA_MODEL=$($PY -c "import json,sys; d=json.loads('''$_JSON'''); print(d.get('model') or '')")
export PARTNER_OLLAMA_TEXT_MODEL=$($PY -c "import json,sys; d=json.loads('''$_JSON'''); print(d.get('text_model') or d.get('model') or '')")
export PARTNER_OLLAMA_EXECUTE_MODEL=$($PY -c "import json,sys; d=json.loads('''$_JSON'''); print(d.get('execute_model') or d.get('model') or '')")
export PARTNER_OLLAMA_VISION_MODEL=$($PY -c "import json,sys; d=json.loads('''$_JSON'''); print(d.get('vision_model') or '')")
export PARTNER_OLLAMA_BASE_URL=$($PY -c "import json,sys; d=json.loads('''$_JSON'''); print(d.get('base_url') or 'http://<ip>:11434/v1')")
export PARTNER_OLLAMA_MAX_INPUT_CHARS=$($PY -c "import json,sys; d=json.loads('''$_JSON'''); print(d.get('max_input_chars') or 30000)")
export PARTNER_OLLAMA_NUM_CTX=$($PY -c "import json,sys; d=json.loads('''$_JSON'''); print(d.get('num_ctx') or 16384)")
export PARTNER_OLLAMA_KEEP_ALIVE=$($PY -c "import json,sys; d=json.loads('''$_JSON'''); print(d.get('keep_alive') or '30m')")
export PARTNER_OLLAMA_LITE_TIMEOUT_SEC=$($PY -c "import json,sys; d=json.loads('''$_JSON'''); print(d.get('lite_timeout_sec') or 300)")
export PARTNER_OLLAMA_DEEP_TIMEOUT_SEC=$($PY -c "import json,sys; d=json.loads('''$_JSON'''); print(d.get('deep_timeout_sec') or 900)")
if [ -z "$PARTNER_OLLAMA_MODEL" ]; then
  echo "FATAL: config/api.json ollama.model 为空，无法装配；请先配置 api.json" >&2
  exit 1
fi
echo "assemble from api.json: MODEL=$PARTNER_OLLAMA_MODEL VISION=$PARTNER_OLLAMA_VISION_MODEL CTX=$PARTNER_OLLAMA_NUM_CTX INPUT=$PARTNER_OLLAMA_MAX_INPUT_CHARS"
fi
# (问题53) 单一权威配置落盘：自愈/autoscaler 抢先拉起的 worker 无本脚本 env，
# 由 partner/runtime/llm_config.py 从该文件兜底读取，保证全进程同配置。
cat > "$WS/state/deploy/llm_config.json" <<EOF
{
  "MODEL": "$PARTNER_OLLAMA_MODEL",
  "TEXT_MODEL": "$PARTNER_OLLAMA_TEXT_MODEL",
  "EXECUTE_MODEL": "$PARTNER_OLLAMA_EXECUTE_MODEL",
  "VISION_MODEL": "$PARTNER_OLLAMA_VISION_MODEL",
  "BASE_URL": "$PARTNER_OLLAMA_BASE_URL",
  "MAX_INPUT_CHARS": "$PARTNER_OLLAMA_MAX_INPUT_CHARS",
  "NUM_CTX": "$PARTNER_OLLAMA_NUM_CTX",
  "KEEP_ALIVE": "$PARTNER_OLLAMA_KEEP_ALIVE",
  "LITE_TIMEOUT_SEC": "$PARTNER_OLLAMA_LITE_TIMEOUT_SEC",
  "DEEP_TIMEOUT_SEC": "$PARTNER_OLLAMA_DEEP_TIMEOUT_SEC"
}
EOF
# (问题53) 同步生成 env 脚本：所有启动/自愈脚本统一 source 此文件，
# 消灭各处硬编码 27b env（restart01/restart_workers/supervisor_loop 等 8 处）。
cat > "$WS/state/deploy/llm_env.sh" <<EOF
export PARTNER_OLLAMA_MODEL="$PARTNER_OLLAMA_MODEL"
export PARTNER_OLLAMA_TEXT_MODEL="$PARTNER_OLLAMA_TEXT_MODEL"
export PARTNER_OLLAMA_EXECUTE_MODEL="$PARTNER_OLLAMA_EXECUTE_MODEL"
export PARTNER_OLLAMA_VISION_MODEL="$PARTNER_OLLAMA_VISION_MODEL"
export PARTNER_OLLAMA_BASE_URL="$PARTNER_OLLAMA_BASE_URL"
export PARTNER_OLLAMA_MAX_INPUT_CHARS="$PARTNER_OLLAMA_MAX_INPUT_CHARS"
export PARTNER_OLLAMA_NUM_CTX="$PARTNER_OLLAMA_NUM_CTX"
export PARTNER_OLLAMA_KEEP_ALIVE="$PARTNER_OLLAMA_KEEP_ALIVE"
export PARTNER_OLLAMA_LITE_TIMEOUT_SEC="$PARTNER_OLLAMA_LITE_TIMEOUT_SEC"
export PARTNER_OLLAMA_DEEP_TIMEOUT_SEC="$PARTNER_OLLAMA_DEEP_TIMEOUT_SEC"
EOF
echo "llm_config.json + llm_env.sh written: $WS/state/deploy/"
# (2026-10-22, 问题54-4) 先强制杀旧 worker，再拉起：start_worker_slot.sh 幂等
# "already running; skip"，旧 worker（DirectAPI 直连 ollama 超时循环）会一直活着，
# 加载旧代码/旧 backend，新消息 job 交给旧 worker 跑就会卡死。杀掉后 6 槽全量
# 以最新代码 + ollama_lite backend 拉起。
pkill -9 -f 'partner.runtime.event_worker' 2>/dev/null || true
pkill -9 -f 'partner.runtime.shared_worker' 2>/dev/null || true
sleep 2
for slot in 0 1 2 3 4 5; do
  mkdir -p "$WS/shared-$slot"
  # (2026-10-23, 问题58) 裸 `bash ... &` 的 worker 会随 deploy.sh 所属
  # WSL 会话/父进程退出被 SIGHUP 带走（实测 deploy 后 8-11 分钟全部消失，
  # 而 setsid nohup 拉起的诊断 worker 稳定存活）。统一用 setsid nohup。
  setsid nohup bash "$REPO/scripts/start_worker_slot.sh" "$slot" \
    >> "~/partner_workspace/shared-$slot/worker.out.log" 2>&1 < /dev/null &
done
sleep 5
# 强制重启实例 01（保证每次 deploy 都加载最新代码；restart01.sh 幂等直启）
pkill -9 -f 'partner --instance-id 01' 2>/dev/null || true
sleep 2
bash "$REPO/scripts/restart01.sh"
sleep 3
# 强制重启 supervisor（同样保证新代码）
pkill -9 -f 'partner.runtime.supervisor' 2>/dev/null || true
sleep 2
bash "$REPO/scripts/start_supervisor.sh" 01 > /tmp/deploy_sup.log 2>&1 || true
sleep 8

# (2026-11-05) 实例01 刚重启时 delivery_ready 需要十几秒才置 true，
# 原来固定 sleep 8 秒后直接 readiness，偶发 [FAIL] 实例01 delivery=starting
# 导致整次部署被判 DEPLOY_WITH_FAILURES。这里先等它真的 ready 再查。
echo "== [6.5/7] 等待实例01 delivery ready =="
for _i in $(seq 1 30); do
  if grep -q '\"delivery_ready\": true' "$WS/instances/01/state/qq_delivery_state.json" 2>/dev/null; then
    echo "delivery ready (${_i}x4s)"
    break
  fi
  sleep 4
done

echo "== [7/7] 就绪检查 ==" 
if bash "$REPO/engineering/readiness.sh"; then
  echo "DEPLOY_OK $(date '+%H:%M:%S') hash=$HASH"
else
  echo "DEPLOY_WITH_FAILURES — 见上方 FAIL 项，先修再发消息"
  exit 1
fi
