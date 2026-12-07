#!/bin/bash
# partner 底层 LLM 后端切换脚本（2026-10-18）
# 用法:
#   bash switch_backend.sh ollama   # 本地 CPU（qwen3.6:27b + qwen2.5:7b + qwen2.5:14b 分层）
#   bash switch_backend.sh api      # 云端 qwen API（qwen3.8-max，读 config/api.json）
# 效果: 改 config/partner_config.json 的 agent.backend → 重启 5 实例 + 5 worker
set -u
WS=~/partner_workspace
CFG=$WS/config/partner_config.json
PY=/home/os/miniconda3/bin/python
ROOT=~/partner

mode="${1:-}"
case "$mode" in
  ollama|local)
    backend="ollama_lite"; model="qwen3.6:27b"; provider="http://127.0.0.1:11434/v1"; classifier="ollama_lite" ;;
  api|qwen|direct)
    backend="direct"; model=""; provider=""; classifier="direct" ;;
  *)
    echo "用法: bash switch_backend.sh ollama | api"
    echo "  ollama = 本地 CPU 推理（免费、慢、质量中）"
    echo "  api    = 云端 qwen3.8-max（快、质量高、消耗 token 配额）"
    exit 1 ;;
esac

echo "== 后端切换: $mode =="

# 健康检查
if [ "$mode" = "ollama" ]; then
  if curl -s --max-time 3 http://127.0.0.1:11434/api/version >/dev/null 2>&1; then
    echo "✓ ollama serve 可达"
  else
    echo "✗ ollama serve 未运行。先启动: setsid nohup ollama serve ... 再重试"
    exit 1
  fi
else
  if grep -q '"api_key": "sk-' "$WS/config/api.json" 2>/dev/null; then
    echo "✓ config/api.json 含 api_key（default_provider=$(grep -o '"default_provider": "[^"]*"' "$WS/config/api.json" | cut -d'"' -f4)）"
  else
    echo "✗ config/api.json 缺 api_key，无法用云端"
    exit 1
  fi
fi

# 写 config（保留其他字段）
$PY - "$CFG" "$backend" "$model" "$provider" "$classifier" <<'PYEOF'
import json, sys
cfg_path, backend, model, provider, classifier = sys.argv[1:6]
d = json.load(open(cfg_path, encoding="utf-8"))
ag = d.setdefault("agent", {})
ag["backend"] = backend
ag["classifier_backend"] = classifier
if model:
    ag["model"] = model
    ag["classifier_model"] = model
if provider:
    ag["provider"] = provider
    ag["classifier_provider"] = provider
json.dump(d, open(cfg_path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("config updated: agent.backend =", backend)
PYEOF

# 重启 5 实例 + 5 worker（加载新后端）
echo "== 重启实例 =="
bash /tmp/restart_ollama.sh
echo "== 完成: 当前 backend = $backend =="
