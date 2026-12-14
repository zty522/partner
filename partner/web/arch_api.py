"""Local (patched) architecture self-inspection API (`/api/arch*`) — Phase 5.

Read-only views that make the componentised architecture observable from the web
console (and by a future self-evolution loop):

* ``GET /api/arch``       — layers, packages per layer, architecture budget vs
  baseline, frozen contracts summary, components, flows, tools, team/session
  counts.
* ``GET /api/arch/check`` — run ``scripts/check_architecture.py`` and return its
  exit code and output tail (bounded, 60 s timeout).
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

_log = logging.getLogger("partner.web.arch_api")


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _workspace() -> Path:
    from flask import current_app

    raw = current_app.config.get("PARTNER_WORKSPACE") or os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace"
    return Path(raw).expanduser().resolve()


#: Layer labels/descriptions the console renders.  Kept here (one source) so a
#: layer rename only needs a backend change; the UI never hardcodes the list.
LAYER_META = (
    {"key": "kernel", "label": "内核", "sub": "kernel · 契约与运行时，最底层，禁止向上依赖"},
    {"key": "capability", "label": "能力", "sub": "capability · 可替换能力与编排组件"},
    {"key": "domain", "label": "领域", "sub": "domain · 领域知识与数据"},
    {"key": "product", "label": "产品", "sub": "product · 事件流、交付、证据与门禁"},
    {"key": "flows", "label": "流程", "sub": "flows · 声明式事件流配方"},
    {"key": "web", "label": "界面", "sub": "web · 唯一 Web 入口与组合根"},
)
BUDGET_LABELS = {
    "kernel_upward": "内核向上依赖",
    "kernel_upward_module_level": "内核模块级向上",
    "kernel_upward_deferred": "内核延迟向上",
    "import_time_cycles": "导入期包环",
    "package_cycles": "包环总数",
}


def _budget_rows(layers: Dict[str, Any]) -> list[Dict[str, Any]]:
    budgets = layers.get("budgets") or {}
    return [{"key": key, "label": label,
             "value": budgets.get(key) if isinstance(budgets, dict) else None}
            for key, label in BUDGET_LABELS.items()]


def _schemas() -> list[Dict[str, str]]:
    """Machine-readable contracts shipped with the code (self-describing)."""

    root = _repo_root() / "partner" / "spec" / "schemas"
    rows: list[Dict[str, str]] = []
    for path in sorted(root.glob("*.json")):
        spec = _read_json(path, {})
        rows.append({
            "id": path.stem,
            "title": str(spec.get("title") or path.stem),
            "path": str(path.relative_to(_repo_root())),
        })
    return rows


def _layers() -> Dict[str, Any]:
    root = _repo_root()
    mapping = _read_json(root / "scripts" / "architecture_map.json", {})
    layers = mapping.get("layers") or {}
    packages = mapping.get("packages") or {}
    per_layer: Dict[str, list[str]] = {str(layer): [] for layer in layers}
    for layer, names in packages.items():
        bucket = per_layer.setdefault(str(layer), [])
        for name in names or []:
            text = str(name)
            if text not in bucket:
                bucket.append(text)
    for bucket in per_layer.values():
        bucket.sort()
    return {
        "layers": layers,
        "packages": per_layer,
        "budgets": {
            "kernel_upward": mapping.get("kernel_upward_budget"),
            "kernel_upward_module_level": mapping.get("kernel_upward_module_level_budget"),
            "kernel_upward_deferred": mapping.get("kernel_upward_deferred_budget"),
            "import_time_cycles": mapping.get("import_time_cycles_budget"),
            "package_cycles": mapping.get("package_cycles_budget"),
        },
        "target_layout": mapping.get("target_layout") or {},
    }


def _frozen() -> Dict[str, Any]:
    root = _repo_root()
    frozen = _read_json(root / "scripts" / "frozen_contracts.json", {})
    flows = frozen.get("flow_names") or []
    events = frozen.get("event_names") or []
    return {
        "flow_count": len(flows),
        "flows": flows,
        "event_count": len(events),
        "flow_registry_version": frozen.get("flow_registry_version", ""),
        "event_catalog_version": frozen.get("event_catalog_version", ""),
        "allowed_routes": frozen.get("allowed_routes") or [],
        "web_delivery_channels": frozen.get("web_delivery_channels") or [],
    }


def _components() -> list[Dict[str, Any]]:
    root = _repo_root() / "partner" / "components"
    rows = []
    if not root.is_dir():
        return rows
    for manifest_path in sorted(root.glob("*/manifest.json")):
        manifest = _read_json(manifest_path, {})
        rows.append({
            "name": manifest.get("name") or manifest_path.parent.name,
            "kind": manifest.get("kind", ""),
            "version": manifest.get("version", ""),
            "summary": manifest.get("summary", ""),
            "provides": sorted((manifest.get("provides") or {}).keys()),
        })
    return rows


def _flow_names() -> list[str]:
    try:
        from partner.event_flows.loader import load_flow_definitions

        active, _ = load_flow_definitions()
        return sorted(active)
    except Exception:  # noqa: BLE001 - inspection must not break the console
        _log.exception("arch: cannot load flow definitions")
        return []


def _tool_names(workspace: Path) -> list[str]:
    try:
        from partner.tools import ToolRegistry, register_builtin_tools

        registry = ToolRegistry()
        register_builtin_tools(registry, str(workspace))
        try:
            from partner.cua.registration import register_cua_tool
            register_cua_tool(registry, workspace)
        except Exception:  # noqa: BLE001 - tool listing must still work
            pass
        describe = getattr(registry, "describe_all", None)
        if callable(describe):
            return sorted(str(row.get("name")) for row in describe())
        return []
    except Exception:  # noqa: BLE001
        _log.exception("arch: cannot list tools")
        return []


def _counts(workspace: Path) -> Dict[str, Any]:
    out: Dict[str, Any] = {"sessions": 0, "teams": 0}
    try:
        from partner.session import SessionLog

        out["sessions"] = len(SessionLog.list_sessions(workspace))
    except Exception:  # noqa: BLE001
        pass
    try:
        from partner.orchestration.team import list_teams

        out["teams"] = len(list_teams(workspace, limit=100))
    except Exception:  # noqa: BLE001
        pass
    return out


def architecture_snapshot(workspace: Path) -> Dict[str, Any]:
    root = _repo_root()
    layers = _layers()
    from partner.web.backend_info import backend_snapshot

    return {
        "layers": layers,
        "layer_defs": list(LAYER_META),
        "budget_rows": _budget_rows(layers),
        "baseline": _read_json(root / "scripts" / "architecture_baseline.json", {}),
        "frozen": _frozen(),
        "components": _components(),
        "schemas": _schemas(),
        "flows": _flow_names(),
        "tools": _tool_names(workspace),
        "counts": _counts(workspace),
        "backend": backend_snapshot(workspace),
    }


def register_arch_routes(app: Any) -> None:
    @app.get("/api/arch")
    def api_arch() -> Any:
        try:
            return architecture_snapshot(_workspace())
        except Exception as exc:  # noqa: BLE001 - read-only surface must answer
            _log.exception("arch snapshot failed")
            return {"error": f"{type(exc).__name__}: {exc}"}, 500

    @app.get("/api/arch/check")
    def api_arch_check() -> Any:
        root = _repo_root()
        script = root / "scripts" / "check_architecture.py"
        if not script.is_file():
            return {"ok": False, "error": "scripts/check_architecture.py not found"}, 404
        try:
            proc = subprocess.run(
                [sys.executable, str(script)],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "architecture check timed out"}, 504
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "output": (proc.stdout or "")[-4000:],
            "stderr": (proc.stderr or "")[-1000:],
        }
