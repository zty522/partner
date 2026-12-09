"""Tests for the subagent runner and the ``spawn_subagent`` tool (step 4)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from partner.kernel.interfaces import LLMResponse
from partner.orchestration.subagent import (
    SpawnSubagentTool,
    SubagentError,
    SubagentRunner,
    make_subagent_result,
)
from partner.tools.descriptor import validate_descriptor
from partner.tools.registry import ToolRegistry


class _FakeProvider:
    """Tiny LLM seam double: one plain answer, no tool calls."""

    name = "fake"

    def __init__(self, answer: str = "子任务完成：工作区里有 3 个文件。") -> None:
        self.answer = answer
        self.calls = 0

    async def chat(self, messages, *, tools=None, max_tokens=2048, temperature=0.0,
                   timeout=120.0, purpose="chat", model=""):
        self.calls += 1
        return LLMResponse(
            content=self.answer,
            tool_calls=[],
            model=model or "fake",
            provider="fake",
            usage={"prompt_tokens": 10, "completion_tokens": 8},
            elapsed_ms=5,
            finish_reason="stop",
        )


def _call(name: str, arguments: dict, call_id: str = "call_1"):
    return SimpleNamespace(call_id=call_id, name=name, arguments=arguments)


def test_runner_returns_small_result_payload(tmp_path):
    runner = SubagentRunner(tmp_path, llm=_FakeProvider(), model="fake")
    result = runner.run("统计工作区文件数量")

    assert result["status"] == "done"
    assert "3 个文件" in result["text"]
    assert result["session_id"].startswith("sess_")
    assert result["tool_calls"] == 0
    assert result["usage"]["completion_tokens"] == 8
    assert result["elapsed_seconds"] >= 0.0
    assert (tmp_path / "sessions" / result["session_id"]).is_dir()


def test_runner_rejects_empty_prompt(tmp_path):
    runner = SubagentRunner(tmp_path, llm=_FakeProvider())
    with pytest.raises(SubagentError):
        runner.run("   ")


def test_spawn_tool_descriptor_is_valid():
    descriptor = SpawnSubagentTool.descriptor
    assert validate_descriptor(descriptor) == []
    assert descriptor.name == "spawn_subagent"
    assert descriptor.side_effects == "read"


def test_spawn_tool_executes_and_returns_audit_meta(tmp_path):
    tool = SpawnSubagentTool(tmp_path, runner=SubagentRunner(tmp_path, llm=_FakeProvider()))
    result = tool.run(_call("spawn_subagent", {"prompt": "列出文件", "title": "子任务"}))

    assert result.ok is True
    assert "子任务完成" in result.content[0]["text"]
    assert result.meta["session_id"].startswith("sess_")
    assert result.meta["status"] == "done"


def test_spawn_tool_requires_prompt(tmp_path):
    tool = SpawnSubagentTool(tmp_path, runner=SubagentRunner(tmp_path, llm=_FakeProvider()))
    result = tool.run(_call("spawn_subagent", {}))

    assert result.ok is False
    assert str(result.error).startswith("ERR_TOOL_SCHEMA")


def test_spawn_tool_can_be_registered(tmp_path):
    registry = ToolRegistry()
    registry.register(SpawnSubagentTool(tmp_path, runner=SubagentRunner(tmp_path, llm=_FakeProvider())))
    described = registry.describe_all()
    names = {item["name"] for item in described}
    assert "spawn_subagent" in names


def test_make_subagent_result_marks_error_statuses():
    payload = {"status": "max_steps", "text": "partial", "error": "", "session_id": "sess_x",
               "steps": 6, "tool_calls": 2, "elapsed_seconds": 1.5}

    result = make_subagent_result(payload)

    assert result.ok is False
    assert result.meta["status"] == "max_steps"
    assert result.meta["session_id"] == "sess_x"
