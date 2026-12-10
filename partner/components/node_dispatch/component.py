"""node_dispatch — 任务图节点派发契约组件（kind=capability）。

说明 Job worker 的节点派发规则：root Job 节点总是可认领；非 root 节点只有
``metadata.execution="scheduled"`` 的图（scheduler 模式 workflow）可认领；投影节点
（Projection）永不派发。执行通过 kernel 端口 ``node_step_executor`` /
``graph_run_recorder``，因此 runtime 不向上依赖 orchestration。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

COMPONENT_NAME = "node_dispatch"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "capability"
COMPONENT_SUMMARY = "任务图节点派发能力组件：说明哪些图节点可被 worker 认领、执行走哪些 kernel 端口。"


class NodeDispatchComponent:
    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.started = False

    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name}

    def stop(self) -> None:
        self.started = False

    def health(self) -> Dict[str, Any]:
        return {"status": "ok" if self.started else "stopped",
                "name": self.name, "started": self.started,
                "version": self.version}

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name, "version": self.version, "kind": self.kind,
            "summary": COMPONENT_SUMMARY,
            "provides": ["node_dispatch:scheduler@1"],
            "api": ["describe_dispatch"],
            "started": self.started,
        }

    def describe_dispatch(self) -> Dict[str, Any]:
        return {
            "worker_claim": "TaskScheduler.claim_next(dispatch='job')",
            "root_nodes": "always claimable (Job mirror; task_id == root_job_id)",
            "non_root_nodes": "claimable only when graph metadata.execution == 'scheduled'",
            "projection_nodes": "never dispatched (flow/plan mirrors, read-only)",
            "inline_workflow_nodes": "executed by the caller thread, never claimed by workers",
            "execution_ports": ["node_step_executor", "graph_run_recorder"],
            "completion": "scheduler.complete → refresh_readiness → dependents become ready",
            "run_record": "state/workflows/runs/<run_id>.json when the graph completes",
        }


def build(ctx: Optional[Any] = None) -> NodeDispatchComponent:
    return NodeDispatchComponent(ctx)
