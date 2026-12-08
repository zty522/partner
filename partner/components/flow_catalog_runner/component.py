"""flow_catalog_runner — 组件协议 v1 样例（kind=flow）。

工厂函数：``build(ctx) -> FlowCatalogRunnerComponent``。

组件从 ``partner.event_flows.registry.build_flow_registry`` 读取真实 Event Flow
目录（目前 28 个 flow），提供：

* ``list_flows()``：name / version / description / 节点数；
* ``describe_flow(name)``：节点、路由、入口与终止节点；
* ``run_flow(name, dry_run=True)``：只生成干跑执行计划（入口 + 拓扑节点序列 +
  预计事件数）。``dry_run=False`` 一律拒绝——真实执行必须走正常的
  ``/api/turn`` 工作路径，由 Job 与 shared_worker 执行，组件不得绕过。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from partner.kernel.ports import flow_registry as build_flow_registry

COMPONENT_NAME = "flow_catalog_runner"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "flow"
COMPONENT_SUMMARY = "Event Flow 目录组件：列出/描述 flow，并生成干跑执行计划；不允许直接真跑。"
COMPONENT_EMIT = "component/flow_catalog_runner/planned"

#: Why a real run is refused.  Kept as a constant so tests and README agree.
DRY_RUN_ONLY_REASON = (
    "执行被拒绝：flow_catalog_runner 只生成干跑执行计划，不直接运行 Event Flow。"
    "真实执行必须走正常的 /api/turn 工作路径（web 入口 → Job → shared_worker），"
    "由运行时负责状态、事件与 receipts。"
)


class FlowCatalogRunnerComponent:
    """Read-only catalog + dry-run planner over the Event Flow registry."""

    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.workspace = getattr(ctx, "workspace", None)
        self.started = False
        self.plan_count = 0
        self._registry: Optional[Any] = None

    # ── protocol lifecycle ─────────────────────────────────────────────
    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name}

    def stop(self) -> None:
        self.started = False
        return None

    def health(self) -> Dict[str, Any]:
        return {
            "status": "ok" if self.started else "stopped",
            "name": self.name,
            "version": self.version,
            "started": self.started,
            "loaded": self._registry is not None,
            "flows": len(self._registry.names()) if self._registry is not None else 0,
            "plans": self.plan_count,
        }

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": COMPONENT_SUMMARY,
            "started": self.started,
            "loaded": self._registry is not None,
            "flow_count": (
                len(self._registry.names()) if self._registry is not None else 0
            ),
            "plans": self.plan_count,
            "dry_run_only": True,
        }

    # ── flow catalog ───────────────────────────────────────────────────
    def list_flows(self) -> List[Dict[str, Any]]:
        registry = self._flow_registry()
        rows: List[Dict[str, Any]] = []
        for name in registry.names():
            definition = registry.get(name)
            rows.append(
                {
                    "name": definition.name,
                    "version": definition.version,
                    "description": definition.description,
                    "node_count": len(definition.nodes),
                    "entry_nodes": self._entry_nodes(definition),
                }
            )
        return rows

    def describe_flow(self, name: str) -> Dict[str, Any]:
        if not isinstance(name, str) or not name:
            return {"ok": False, "error": "flow name 必须是非空字符串"}
        registry = self._flow_registry()
        try:
            definition = registry.get(name)
        except KeyError:
            return {
                "ok": False,
                "name": name,
                "error": f"未知 flow：{name}",
                "available": registry.names(),
            }
        nodes = [
            {
                "node_id": node.node_id,
                "event_type": node.event_type,
                "depends_on": list(node.depends_on),
                "when_route": node.when_route,
                "optional": bool(node.optional),
                "branch_id": node.branch_id,
            }
            for node in definition.nodes
        ]
        routes = sorted({node.when_route for node in definition.nodes if node.when_route})
        conditional = [
            node.node_id for node in definition.nodes if node.when_route or node.when_output
        ]
        return {
            "ok": True,
            "name": definition.name,
            "version": definition.version,
            "description": definition.description,
            "node_count": len(definition.nodes),
            "nodes": nodes,
            "entry_nodes": self._entry_nodes(definition),
            "terminal_nodes": self._terminal_nodes(definition),
            "routes": routes,
            "conditional_nodes": conditional,
            "branches": sorted({node.branch_id for node in definition.nodes}),
        }

    def run_flow(self, name: str, dry_run: bool = True) -> Dict[str, Any]:
        described = self.describe_flow(name)
        if not described.get("ok"):
            return described
        if not dry_run:
            return {
                "ok": False,
                "dry_run": False,
                "rejected": True,
                "name": described["name"],
                "version": described["version"],
                "reason": DRY_RUN_ONLY_REASON,
            }

        definition = self._flow_registry().get(name)
        sequence = self._topological_order(definition)
        self.plan_count += 1
        plan: Dict[str, Any] = {
            "ok": True,
            "dry_run": True,
            "name": described["name"],
            "version": described["version"],
            "description": described["description"],
            "entry_nodes": described["entry_nodes"],
            "node_sequence": sequence,
            "node_count": described["node_count"],
            "estimated_events": len(sequence),
        }
        self._emit(plan)
        return plan

    # ── internals ──────────────────────────────────────────────────────
    def _flow_registry(self) -> Any:
        if self._registry is None:
            workspace = str(self.workspace) if self.workspace is not None else None
            self._registry = build_flow_registry(workspace)
        return self._registry

    @staticmethod
    def _entry_nodes(definition: Any) -> List[str]:
        return [node.node_id for node in definition.nodes if not node.depends_on]

    @staticmethod
    def _terminal_nodes(definition: Any) -> List[str]:
        depended = {dep for node in definition.nodes for dep in node.depends_on}
        return [node.node_id for node in definition.nodes if node.node_id not in depended]

    @staticmethod
    def _topological_order(definition: Any) -> List[str]:
        """Deterministic topological order over ``depends_on`` edges.

        The registry already rejects cycles and unreachable nodes; this loop
        keeps a defensive ``break`` so a malformed definition cannot hang.
        """

        pending: List[str] = [node.node_id for node in definition.nodes]
        depends = {node.node_id: set(node.depends_on) for node in definition.nodes}
        ordered: List[str] = []
        while pending:
            progressed = False
            for node_id in list(pending):
                if depends[node_id] <= set(ordered):
                    ordered.append(node_id)
                    pending.remove(node_id)
                    progressed = True
            if not progressed:
                break
        # Append anything left (should not happen) to avoid silently dropping.
        ordered.extend(pending)
        return ordered

    def _emit(self, payload: Dict[str, Any]) -> None:
        emit = getattr(self.ctx, "emit", None) if self.ctx is not None else None
        if not callable(emit):
            return
        try:
            emit(COMPONENT_EMIT, payload)
        except Exception:  # noqa: BLE001 - emitting must never break a plan
            pass


def build(ctx: Optional[Any] = None) -> FlowCatalogRunnerComponent:
    """Factory used by the component registry (``entrypoint``)."""

    return FlowCatalogRunnerComponent(ctx)
