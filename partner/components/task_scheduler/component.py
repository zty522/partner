"""task_scheduler — 任务图调度能力组件（kind=capability）。

包装 ``partner.orchestration.scheduler.TaskScheduler`` 与
``partner.orchestration.task_store.JsonTaskStore``：只暴露「调度契约」的
可发现视图（认领模式、租约字段、状态机、存储位置），不替任何调用方认领任务，
也不改变调度语义。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

COMPONENT_NAME = "task_scheduler"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "capability"
COMPONENT_SUMMARY = "任务图调度能力组件：暴露认领/租约/状态语义与图存储位置，供自进化读取调度契约。"

_TASK_STATES = ["pending", "blocked", "ready", "running", "succeeded",
                "failed", "skipped", "cancelled"]
_DISPATCH_MODES = ["job", "any"]


class TaskSchedulerComponent:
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
            "provides": ["task_scheduler:scheduler@1", "task_store:json_store@1"],
            "api": ["describe_scheduler", "graph_dir"],
            "started": self.started,
        }

    # ── capability surface ─────────────────────────────────────────────
    def workspace(self) -> Path:
        return Path(self.ctx.workspace) if self.ctx is not None else Path.cwd()

    def graph_dir(self) -> str:
        return str(self.workspace() / "state" / "tasks")

    def describe_scheduler(self) -> Dict[str, Any]:
        rows = 0
        try:
            from partner.orchestration.task_store import JsonTaskStore

            store = JsonTaskStore(self.workspace())
            rows = len(list(store.list_graphs(limit=50)))
        except Exception:  # noqa: BLE001 - inspection must not fail the registry
            rows = 0
        return {
            "dispatch_modes": list(_DISPATCH_MODES),
            "claim_requires_status": "ready",
            "lease_fields": ["lease_owner", "lease_expiry", "fencing_token"],
            "task_states": list(_TASK_STATES),
            "graph_dir": self.graph_dir(),
            "graphs_visible": rows,
            "single_owner": "任务图租约 + Job 权威租约（claim_job + fencing）",
        }


def build(ctx: Optional[Any] = None) -> TaskSchedulerComponent:
    return TaskSchedulerComponent(ctx)
