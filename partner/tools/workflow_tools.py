"""Model-facing tools for the data-driven workflow layer (2026-12-10).

A workflow is a JSON orchestration document under ``<workspace>/workflows/``
(schema: ``partner/spec/schemas/workflow.schema.json``).  These tools let the
main agent list and run one *existing* document by name — it can never author a
new script from a tool call, and subagents never receive ``workflow_run`` (that
would allow recursive workflow spawning).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .descriptor import ToolDescriptor
from .errors import ERR_TOOL_INTERNAL
from .pipeline import ToolCall, ToolResult

WORKFLOW_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,62}$")
WORKFLOW_DIR = "workflows"


def _workflow_dir(workspace: Any) -> Path:
    root = Path(str(workspace)).expanduser().resolve()
    return root / WORKFLOW_DIR


def _read_documents(directory: Path) -> list[dict[str, Any]]:
    """Read workflow documents without importing the orchestration package.

    Listing stays a pure JSON read so this capability tool depends only on the
    kernel (the cycle budget forbids tools -> orchestration).
    """

    rows: list[dict[str, Any]] = []
    if not directory.is_dir():
        return rows
    for path in sorted(directory.glob("*.json")):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(document, dict):
            continue
        steps = document.get("steps")
        if not isinstance(steps, list) or not steps:
            continue
        rows.append({
            "name": str(document.get("name") or path.stem),
            "description": str(document.get("description") or ""),
            "steps": [step for step in steps if isinstance(step, dict)],
        })
    return rows


def _tool_text(call: ToolCall, name: str, text: str, *, meta: Any = None) -> ToolResult:
    return ToolResult(
        call_id=str(getattr(call, "call_id", "") or ""),
        name=name,
        ok=True,
        content=[{"type": "text", "text": str(text)}],
        meta=dict(meta or {}),
    )


class WorkflowListTool:
    """List the workflow documents this workspace can run."""

    descriptor = ToolDescriptor(
        name="workflow_list",
        description=(
            "List the data-driven workflow documents under <workspace>/workflows. "
            "Each row shows the document name, description and step kinds."
        ),
        inputs={"type": "object", "properties": {}, "additionalProperties": False},
        timeout_seconds=30,
        side_effects="read",
        tags=("workflow", "orchestration"),
    )

    def __init__(self, workspace: str | Any) -> None:
        self.workspace = Path(str(workspace)).expanduser().resolve()

    def run(self, call: ToolCall) -> ToolResult:
        directory = _workflow_dir(self.workspace)
        docs = _read_documents(directory)
        if not docs:
            return _tool_text(call, self.descriptor.name,
                              "当前工作区还没有 workflow 文档（目录：workflows/）。")
        lines = []
        for doc in docs:
            kinds = ",".join(sorted({str(step.get("kind") or "") for step in doc["steps"]}))
            lines.append(f"- {doc['name']} ({len(doc['steps'])} steps: {kinds}): "
                         f"{str(doc.get('description') or '').strip()[:120]}")
        return _tool_text(call, self.descriptor.name, "\n".join(lines),
                          meta={"count": len(docs)})


class WorkflowRunTool:
    """Run one existing workflow document by name."""

    descriptor = ToolDescriptor(
        name="workflow_run",
        description=(
            "Run one workflow document from <workspace>/workflows by name. "
            "dispatch=inline runs the steps now (bounded, read-only subagent/eval steps); "
            "dispatch=scheduler hands the DAG to the executor worker pool and returns the run id."
        ),
        inputs={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Workflow document name (file stem under workflows/).",
                },
                "dispatch": {
                    "type": "string",
                    "enum": ["inline", "scheduler"],
                    "default": "inline",
                    "description": "inline runs now; scheduler queues the task graph for workers.",
                },
            },
            "required": ["name"],
            "additionalProperties": False,
        },
        timeout_seconds=600,
        side_effects="network",
        tags=("workflow", "orchestration", "run"),
    )

    def __init__(self, workspace: str | Any, *, model: str = "") -> None:
        self.workspace = Path(str(workspace)).expanduser().resolve()
        self.model = str(model or "")

    def run(self, call: ToolCall) -> ToolResult:
        from partner.kernel.ports import workflow_runner

        arguments = dict(call.arguments or {})
        name = str(arguments.get("name") or "").strip()
        if not WORKFLOW_NAME_RE.match(name):
            raise _error("name must match ^[a-z][a-z0-9_-]{1,62}$")
        dispatch = str(arguments.get("dispatch") or "inline").strip().lower()
        if dispatch not in {"inline", "scheduler"}:
            raise _error("dispatch must be inline or scheduler")
        path = _workflow_dir(self.workspace) / f"{name}.json"
        if not path.is_file():
            raise _error(f"workflow not found: {name}")
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise _error(f"workflow document is invalid: {exc}") from None
        if not isinstance(document, dict):
            raise _error("workflow document must be a JSON object")
        try:
            record = workflow_runner()(self.workspace, document,
                                       dispatch=dispatch, model=self.model)
        except ValueError as exc:  # user-level data error (WorkflowError subclasses)
            raise _error(f"workflow cannot run: {exc}") from None
        summary = {
            "run_id": record.get("run_id"),
            "workflow": name,
            "status": record.get("status"),
            "dispatch": dispatch,
            "steps": {step_id: row.get("status")
                      for step_id, row in (record.get("steps") or {}).items()},
        }
        return _tool_text(call, self.descriptor.name,
                          json.dumps(summary, ensure_ascii=False),
                          meta=summary)


def _error(message: str) -> Exception:
    from .errors import ToolError

    return ToolError(ERR_TOOL_INTERNAL, message)


__all__ = ["WORKFLOW_DIR", "WORKFLOW_NAME_RE", "WorkflowListTool", "WorkflowRunTool"]
