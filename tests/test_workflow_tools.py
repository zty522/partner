"""Regression (2026-12-10): model-facing workflow tools.

The main agent can list and run an existing workflow document by name; a
subagent never gets ``workflow_run`` (nested workflow spawning would recurse).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.tools.builtin import builtin_tools
from partner.tools.errors import ERR_TOOL_INTERNAL, ToolError
from partner.tools.pipeline import ToolCall
from partner.tools.workflow_tools import WorkflowListTool, WorkflowRunTool


def _workspace(tmp_path: Path) -> Path:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "hello.json").write_text(json.dumps({
        "api_version": 1,
        "name": "hello",
        "description": "demo workflow",
        "steps": [{"id": "answer", "kind": "agent_turn", "prompt": "answer"}],
    }), encoding="utf-8")
    return tmp_path


def _call(name: str, arguments: dict, call_id: str = "call_1") -> ToolCall:
    return ToolCall(call_id=call_id, name=name, arguments=arguments)


def test_workflow_list_reads_documents(tmp_path):
    workspace = _workspace(tmp_path)
    result = WorkflowListTool(workspace).run(_call("workflow_list", {}))
    assert result.ok is True
    text = result.content[0]["text"]
    assert "hello" in text
    assert "agent_turn" in text


def test_workflow_run_inline_returns_run_summary(tmp_path, monkeypatch):
    workspace = _workspace(tmp_path)
    calls = {}

    def fake_run(self, workflow, *, dispatch="inline"):
        calls["dispatch"] = dispatch
        calls["name"] = workflow.name
        return {"run_id": "wf_test", "status": "completed",
                "steps": {"answer": {"status": "succeeded"}}}

    from partner.orchestration import workflow as workflow_module

    monkeypatch.setattr(workflow_module.WorkflowRunner, "run", fake_run)
    result = WorkflowRunTool(workspace).run(
        _call("workflow_run", {"name": "hello", "dispatch": "inline"}))
    payload = json.loads(result.content[0]["text"])
    assert payload == {"run_id": "wf_test", "workflow": "hello",
                       "status": "completed", "dispatch": "inline",
                       "steps": {"answer": "succeeded"}}
    assert calls == {"dispatch": "inline", "name": "hello"}


def test_workflow_run_rejects_unknown_or_unsafe_names(tmp_path):
    workspace = _workspace(tmp_path)
    tool = WorkflowRunTool(workspace)
    with pytest.raises(ToolError) as info:
        tool.run(_call("workflow_run", {"name": "../etc/passwd"}))
    assert info.value.code == ERR_TOOL_INTERNAL
    with pytest.raises(ToolError) as info:
        tool.run(_call("workflow_run", {"name": "missing"}))
    assert info.value.code == ERR_TOOL_INTERNAL


def test_subagents_never_receive_workflow_run(tmp_path):
    names = {tool.descriptor.name for tool in builtin_tools(tmp_path)}
    assert "workflow_list" in names
    assert "workflow_run" not in names
    agent_names = {tool.descriptor.name
                   for tool in builtin_tools(tmp_path, allow_workflow_run=True)}
    assert "workflow_run" in agent_names
