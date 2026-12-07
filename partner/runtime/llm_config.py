"""Unified LLM/ollama runtime config (统一模型配置读取).

权威链（2026-10-23, 问题53 用户要求"config 切换、零硬编码"）：
  1. env PARTNER_OLLAMA_*（deploy.sh 装配时注入，或手动覆盖）
  2. config/api.json 的 ollama 块（唯一配置源，用户在此切换模型/后端）
  3. 无 → 调用方自行报错（本模块返回默认值，适配器层校验）

deploy.sh 生成的 state/deploy/llm_config.json 只是装配快照，不作为权威。
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

# key 映射：本模块的扁平 key → api.json ollama 块的字段名
_KEYMAP = {
    "MODEL": "model",
    "TEXT_MODEL": "text_model",
    "EXECUTE_MODEL": "execute_model",
    "VISION_MODEL": "vision_model",
    "BASE_URL": "base_url",
    "MAX_INPUT_CHARS": "max_input_chars",
    "NUM_CTX": "num_ctx",
    "KEEP_ALIVE": "keep_alive",
    "LITE_TIMEOUT_SEC": "lite_timeout_sec",
    "DEEP_TIMEOUT_SEC": "deep_timeout_sec",
}


@lru_cache(maxsize=1)
def _api_config() -> dict:
    """读 config/api.json 的 ollama 块（权威配置源）。"""
    pointer = os.path.expanduser("~/.partner_workspace")
    roots = []
    if os.path.exists(pointer):
        raw = open(pointer, encoding="utf-8", errors="replace").read().strip()
        norm = raw.replace("\\", "/")
        if os.path.isabs(norm):
            roots.append(norm)
        elif len(norm) >= 2 and norm[1] == ":":
            roots.append("/mnt/" + norm[0].lower() + norm[2:])
    roots.append("~/partner_workspace")
    for root in roots:
        try:
            data = json.loads(
                Path(root, "config", "api.json").read_text(encoding="utf-8"))
            block = data.get("ollama") or {}
            if isinstance(block, dict):
                return dict(block)
        except Exception:  # noqa: BLE001
            continue
    return {}


def _snapshot_config() -> dict:
    """deploy 装配快照（兼容旧部署；非权威，仅当 api.json 缺失时兜底）。"""
    try:
        return json.loads(
            Path("~/partner_workspace/state/deploy/llm_config.json")
            .read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def get(key: str, default: str = "") -> str:
    """读取配置项：env 优先 → api.json ollama 块 → deploy 快照 → default。"""
    val = os.getenv(f"PARTNER_OLLAMA_{key}")
    if val:
        return val
    api_key = _KEYMAP.get(key, key.lower())
    val = _api_config().get(api_key)
    if val not in (None, ""):
        return str(val)
    return str(_snapshot_config().get(key, default))


def get_int(key: str, default: int) -> int:
    try:
        return int(get(key, str(default)))
    except (TypeError, ValueError):
        return default


def get_float(key: str, default: float) -> float:
    try:
        return float(get(key, str(default)))
    except (TypeError, ValueError):
        return default
