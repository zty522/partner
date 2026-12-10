"""workflow_runner — 数据驱动编排能力组件（kind=flow）。

包装 ``partner.orchestration.workflow``：把 ``<workspace>/workflows/*.json``
的编排文档做成可发现视图（名称、步骤、类型），供自进化读取和校验；
执行入口仍由 ``WorkflowRunner`` / worker 节点派发负责，本组件不执行流程。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

COMPONENT_NAME = "workflow_runner"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "flow"
COMPONENT_SUMMARY = "数据驱动 workflow 能力组件：列出并校验工作区 workflows/*.json 编排文档。"


class WorkflowRunnerComponent:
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
            "provides": ["workflow:runner@1"],
            "api": ["list_workflows", "describe_workflow", "workflow_dir"],
            "started": self.started,
        }

    # ── capability surface ─────────────────────────────────────────────
    def workflow_dir(self) -> str:
        workspace = Path(self.ctx.workspace) if self.ctx is not None else Path.cwd()
        return str(workspace / "workflows")

    def list_workflows(self) -> Dict[str, Any]:
        from partner.orchestration.workflow import WorkflowError, list_workflows

        directory = Path(self.workflow_dir())
        rows: List[Dict[str, Any]] = []
        if directory.is_dir():
            try:
                for doc in list_workflows(directory):
                    rows.append({
                        "name": doc.name,
                        "description": str(doc.description or ""),
                        "steps": [{"id": step.step_id, "kind": step.kind,
                                   "depends_on": list(step.depends_on or [])}
                                  for step in doc.steps],
                        "api_version": doc.version,
                    })
            except WorkflowError:
                rows = []
        return {"workflows": rows, "count": len(rows),
                "directory": str(directory),
                "supported_step_kinds": ["agent_turn", "subagent", "eval"]}

    def describe_workflow(self, name: str) -> Dict[str, Any]:
        payload = self.list_workflows()
        for row in payload["workflows"]:
            if row["name"] == str(name):
                return row
        return {"name": str(name), "missing": True}


def build(ctx: Optional[Any] = None) -> WorkflowRunnerComponent:
    return WorkflowRunnerComponent(ctx)
