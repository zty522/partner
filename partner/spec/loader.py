"""Loader for the machine-readable spec contracts (``partner/spec/schemas``).

The JSON Schema files are the canonical, reviewable contract.  For robustness
(some deployment trees are synced file-by-file and may briefly lack
``partner/spec/schemas/``), the schemas actually required by the runtime are
also embedded below as Python data.  A schema file on disk always wins; the
embedded copy is only a fallback.

Public API::

    load_schema("component")          -> dict (JSON Schema)
    load_component_schema()           -> dict
    list_schemas()                    -> ["component", ...]
    schema_dir()                      -> Path
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Dict, List

_SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"


# ── embedded fallbacks (must stay in sync with partner/spec/schemas/*.json) ──
_COMPONENT_SCHEMA: Dict[str, object] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "partner://spec/component.schema.json",
    "title": "Partner Component Manifest (api_version 1)",
    "description": (
        "每个 partner 组件目录下的 manifest.json 必须符合本 schema。"
        "组件是自进化可读、可替换、可测试的最小单元。"
    ),
    "type": "object",
    "additionalProperties": False,
    "required": [
        "name",
        "version",
        "kind",
        "summary",
        "api_version",
        "entrypoint",
        "docs",
    ],
    "properties": {
        "name": {
            "type": "string",
            "pattern": "^[a-z][a-z0-9_.-]{1,63}$",
            "description": "全局唯一组件名（小写字母开头，允许 a-z0-9_.-）",
        },
        "version": {
            "type": "string",
            "pattern": "^[0-9]+\\.[0-9]+\\.[0-9]+([-+][A-Za-z0-9.-]+)?$",
            "description": "语义化版本号",
        },
        "kind": {
            "type": "string",
            "enum": [
                "tool",
                "llm",
                "flow",
                "projection",
                "capability",
                "policy",
                "storage",
            ],
            "description": (
                "组件类型：tool=模型可调用工具；llm=模型提供方；flow=事件流程；"
                "projection=会话日志投影；capability=能力缝提供方；"
                "policy=流水线策略钩子；storage=持久化后端"
            ),
        },
        "summary": {
            "type": "string",
            "minLength": 4,
            "maxLength": 200,
            "description": "一句话说明（中文或英文），面向模型与自进化阅读",
        },
        "api_version": {
            "type": "integer",
            "const": 1,
            "description": "组件协议版本，当前只接受 1",
        },
        "entrypoint": {
            "type": "string",
            "pattern": "^[A-Za-z0-9_./-]+\\.py:[A-Za-z_][A-Za-z0-9_]*$",
            "description": "相对于组件目录的 Python 文件与工厂函数，例如 component.py:build",
        },
        "provides": {
            "type": "object",
            "additionalProperties": {"type": "string"},
            "description": (
                "提供给系统其他部分的能力，例如 "
                '{"tool": "web_fetch@1", "capability": "fs@1"}'
            ),
        },
        "requires": {
            "type": "object",
            "additionalProperties": {"type": "string"},
            "description": '依赖的能力与最低版本，例如 {"llm": "^1", "session": "^1"}',
        },
        "inputs": {
            "type": "object",
            "description": (
                "inputs 为 JSON Schema（draft 2020-12 子集："
                "type/properties/required/additionalProperties/items/enum/const/description）"
            ),
        },
        "outputs": {
            "type": "object",
            "description": "输出 JSON Schema（同上）",
        },
        "emits": {
            "type": "array",
            "items": {"type": "string"},
            "description": "本组件可能写入会话日志的事件类型，例如 tool/call、tool/result",
        },
        "docs": {
            "type": "string",
            "description": "组件目录内的说明文档相对路径（通常 README.md）",
        },
        "tags": {
            "type": "array",
            "items": {"type": "string"},
            "description": "检索标签",
        },
        "owner": {
            "type": "string",
            "description": "维护者/生成者，例如 partner 或 evolution",
        },
        "enabled": {
            "type": "boolean",
            "description": "默认是否启用；组件注册表仍以 profile 配置为准",
        },
    },
}

_EMBEDDED_SCHEMAS: Dict[str, Dict[str, object]] = {
    "component": _COMPONENT_SCHEMA,
}


def schema_dir() -> Path:
    """Return the directory that holds the canonical ``*.schema.json`` files."""

    return _SCHEMA_DIR


def load_schema(name: str) -> Dict[str, object]:
    """Load one schema by short name (``"component"``, ``"tool"``, ...).

    Resolution order: ``<schema_dir>/<name>.schema.json`` on disk, then the
    embedded fallback.  Raises :class:`FileNotFoundError` when neither exists.
    """

    schema_path = _SCHEMA_DIR / f"{name}.schema.json"
    if schema_path.is_file():
        raw = schema_path.read_text(encoding="utf-8")
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError as exc:  # pragma: no cover - defensive
            raise ValueError(
                f"invalid JSON schema file {schema_path}: {exc.msg} (line {exc.lineno})"
            ) from exc
        if not isinstance(loaded, dict):
            raise ValueError(f"JSON schema file {schema_path} must contain an object")
        return loaded

    if name in _EMBEDDED_SCHEMAS:
        return copy.deepcopy(_EMBEDDED_SCHEMAS[name])

    raise FileNotFoundError(f"no JSON schema named {name!r} in {_SCHEMA_DIR}")


def load_component_schema() -> Dict[str, object]:
    """Return the component manifest JSON Schema (api_version 1)."""

    return load_schema("component")


def list_schemas() -> List[str]:
    """Return the short names of every known schema (files + embedded)."""

    names = set(_EMBEDDED_SCHEMAS)
    if _SCHEMA_DIR.is_dir():
        for path in _SCHEMA_DIR.glob("*.schema.json"):
            names.add(path.name[: -len(".schema.json")])
    return sorted(names)
