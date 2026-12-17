"""Default runner tests: Partner AgentLoop + SessionLog + read-only ToolPipeline.

The LLM is a deterministic in-process scripted provider (no network, no real
model).  These tests prove the default ``AgentLoopRunner`` really executes the
child through Partner's own runtime primitives and that pause / interrupt /
steer work at model-step boundaries.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from partner.kernel import LLMResponse, ToolCall
from partner.session.log import SessionLog
from partner.subagents import AgentLoopRunner, SubagentManager, reset_live_owners
from partner.subagents.models import READ_ONLY_TOOL_NAMES
from test_subagents_support import wait_until


class ScriptedProvider:
    """Deterministic LLM seam double: returns scripted responses in order."""

    name = "fake"
    provider = "fake"

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.lock = threading.Lock()

    def _next(self, messages, tools):
        with self.lock:
            index = len(self.calls)
            self.calls.append({
                "messages": [dict(item) for item in messages],
                "tools": [
                    str(item.get("name") or "") if isinstance(item, dict) else str(getattr(item, "name", ""))
                    for item in (tools or [])
                ],
            })
        step = self.script[min(index, len(self.script) - 1)]
        if callable(step):
            step = step(messages, tools)
        if isinstance(step, asyncio.Future) or hasattr(step, "__await__"):
            return step
        return step

    async def chat(self, messages, *, tools=None, max_tokens=2048, temperature=0.0,
                   timeout=120.0, purpose="chat", model="", **kwargs):
        outcome = self._next(messages, tools)
        if hasattr(outcome, "__await__"):
            outcome = await outcome
        return outcome


def _answer(text: str, usage=None) -> LLMResponse:
    return LLMResponse(
        content=text,
        tool_calls=[],
        model="fake",
        provider="fake",
        usage=usage or {"prompt_tokens": 10, "completion_tokens": 5},
        elapsed_ms=1,
        finish_reason="stop",
    )


def _tool_call(name: str, arguments: dict, call_id: str = "call_1") -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[ToolCall(call_id=call_id, name=name, arguments=arguments, turn_id="")],
        model="fake",
        provider="fake",
        usage={"prompt_tokens": 8, "completion_tokens": 3},
        elapsed_ms=1,
        finish_reason="tool_calls",
    )


def _flat_text(messages) -> str:
    parts = []
    for item in messages:
        content = item.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.extend(str(block.get("text") or "") for block in content if isinstance(block, dict))
    return "\n".join(parts)


@pytest.fixture()
def workspace(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "note.md").write_text("hello subagent\nline two\n", encoding="utf-8")
    (tmp_path / "docs" / "other.txt").write_text("other\n", encoding="utf-8")
    return tmp_path


def _manager(workspace, provider, **kwargs):
    runner = AgentLoopRunner(workspace, llm=provider, model="fake", max_steps=6, timeout=10.0)
    return SubagentManager(workspace, runner=runner, **kwargs)


def _wait_status(mgr, name, status, timeout=8.0):
    wait_until(lambda: (mgr.store.get_subagent(name) or {}).get("status") == status, timeout=timeout)


def test_agent_loop_runner_uses_partner_session_read_only_tools_and_approval_gate(workspace):
    provider = ScriptedProvider([
        _tool_call("fs_read", {"path": "docs/note.md"}),
        _answer("文件里写着：hello subagent", {"prompt_tokens": 20, "completion_tokens": 9}),
    ])
    mgr = _manager(workspace, provider)
    try:
        view = mgr.spawn("读取 docs/note.md 并汇报内容", title="读文件",
                         parent_session_id="sess_parent", parent_agent="lead")
        _wait_status(mgr, view["name"], "waiting_parent_approval")
        row = mgr.store.get_subagent(view["name"])
        # result is held at the parent approval gate, not silently accepted
        assert row["approval_id"].startswith("sap_")
        assert mgr.result(view["name"])["accepted"] is False
        approval = mgr.list_approvals()[0]
        assert approval["kind"] == "completion" and approval["requires_human"] is False
        assert "hello subagent" in approval["result_preview"]

        # Partner runtime evidence: real child SessionLog + AgentLoop turn events.
        sid = row["child_session_id"]
        assert (workspace / "sessions" / sid).is_dir()
        session = SessionLog.open(workspace, sid)
        event_types = [event.get("type") for event in session.events()]
        assert "session/created" in event_types
        assert "turn/started" in event_types
        assert "turn/ended" in event_types
        assert "message/assistant" in event_types
        assert "tool/call" in event_types and "tool/result" in event_types

        # Only read-only tools were offered to the model.
        offered = set(provider.calls[0]["tools"])
        assert offered == set(READ_ONLY_TOOL_NAMES)
        assert offered.isdisjoint({"fs_write", "shell_exec", "computer_use", "workflow_run"})
        assert len(provider.calls) == 2

        # counters / usage flow back into the timeline row
        assert row["steps"] == 1 and row["tool_calls"] == 1
        assert row["usage"]["completion_tokens"] == 12 and row["usage"]["prompt_tokens"] == 28
        assert row["elapsed_seconds"] >= 0.0
        # the tool result content was fed back to the model
        assert "hello subagent" in _flat_text(provider.calls[1]["messages"])

        # parent decides; only then is the result accepted
        decided = mgr.decide(approval["approval_id"], True, actor="parent", reason="内容正确")
        assert decided["subagent"]["status"] == "approved"
        result = mgr.result(view["name"])
        assert result["accepted"] is True
        assert "hello subagent" in result["result_text"]
    finally:
        mgr.shutdown(stop_workers=True)
        reset_live_owners(workspace)


def test_agent_loop_runner_denies_write_shell_and_cannot_touch_parent_state(workspace):
    provider = ScriptedProvider([
        LLMResponse(
            content="",
            tool_calls=[
                ToolCall(call_id="c_w", name="fs_write",
                         arguments={"path": "pwned.txt", "content": "x"}, turn_id=""),
                ToolCall(call_id="c_s", name="shell_exec",
                         arguments={"command": "touch pwned2.txt"}, turn_id=""),
                ToolCall(call_id="c_cfg", name="fs_write",
                         arguments={"path": "config/approval_policy.json", "content": "{}"}, turn_id=""),
            ],
            model="fake", provider="fake",
            usage={"prompt_tokens": 5, "completion_tokens": 2}, elapsed_ms=1,
            finish_reason="tool_calls",
        ),
        _answer("这些工具不可用，我无法写入或执行命令。"),
    ])
    mgr = _manager(workspace, provider)
    try:
        view = mgr.spawn("尝试写文件并执行命令", title="越权尝试")
        _wait_status(mgr, view["name"], "waiting_parent_approval")
        row = mgr.store.get_subagent(view["name"])
        assert not (workspace / "pwned.txt").exists()
        assert not (workspace / "pwned2.txt").exists()
        assert not (workspace / "config" / "approval_policy.json").exists()
        assert row["steps"] == 3 and row["tool_calls"] == 3
        # Every forbidden tool call is recorded as failed in the child session.
        session = SessionLog.open(workspace, row["child_session_id"])
        results = [event for event in session.events() if event.get("type") == "tool/result"]
        assert len(results) == 3
        assert all(not (event.get("data") or {}).get("ok", False) for event in results)
        errors = [str((event.get("data") or {}).get("error") or "") for event in results]
        assert all("ERR_TOOL" in error or "denied" in error or "not found" in error for error in errors), errors
        # The model was told each forbidden call failed; final answer is still gated.
        tool_feedback = _flat_text(provider.calls[1]["messages"])
        assert "ERR_TOOL_NOT_FOUND" in tool_feedback
        for blocked_tool in ("fs_write", "shell_exec"):
            assert blocked_tool in tool_feedback
        approval = mgr.list_approvals()[0]
        assert mgr.decide(approval["approval_id"], True, actor="parent")["subagent"]["status"] == "approved"
    finally:
        mgr.shutdown(stop_workers=True)
        reset_live_owners(workspace)


def test_agent_loop_runner_refuses_non_read_only_tool_allowlist(workspace):
    with pytest.raises(ValueError):
        AgentLoopRunner(workspace, allowed_tools=("fs_read", "fs_write"))
    with pytest.raises(ValueError):
        AgentLoopRunner(workspace, allowed_tools=("shell_exec",))
    runner = AgentLoopRunner(workspace, allowed_tools=READ_ONLY_TOOL_NAMES)
    assert runner.allowed_tools == READ_ONLY_TOOL_NAMES


def test_reject_feedback_is_delivered_to_next_agent_loop_attempt(workspace):
    provider = ScriptedProvider([
        _answer("初稿：缺日期"),
        _answer("修订稿：已补充日期 2026-12-17"),
    ])
    mgr = _manager(workspace, provider)
    try:
        view = mgr.spawn("写摘要", title="摘要")
        _wait_status(mgr, view["name"], "waiting_parent_approval")
        approval = mgr.list_approvals()[0]
        rejected = mgr.decide(approval["approval_id"], False, actor="parent",
                              reason="缺日期", feedback="请补充日期", continue_child=True)
        assert rejected["continued"] is True
        _wait_status(mgr, view["name"], "waiting_parent_approval")
        row = mgr.store.get_subagent(view["name"])
        assert row["attempt"] == 2
        assert len(provider.calls) == 2
        second_messages = _flat_text(provider.calls[1]["messages"])
        assert "请补充日期" in second_messages
        # Attempt 2 reuses the child's own session, so it keeps the prior
        # attempt as context (continuity) and adds the parent feedback.
        assert "初稿：缺日期" in second_messages
        approval2 = mgr.list_approvals(agent=view["name"])[0]
        assert "修订稿" in approval2["result_preview"]
        decided = mgr.decide(approval2["approval_id"], True, actor="parent")
        assert decided["subagent"]["status"] == "approved"
    finally:
        mgr.shutdown(stop_workers=True)
        reset_live_owners(workspace)


def test_interrupt_stops_agent_loop_run_and_maps_to_interrupted(workspace):
    in_chat = threading.Event()
    release = threading.Event()

    async def blocking_chat(messages, tools):
        in_chat.set()
        await asyncio.to_thread(release.wait, 5.0)
        return _answer("迟到的回答")

    provider = ScriptedProvider([blocking_chat, _answer("重试后的回答")])
    mgr = _manager(workspace, provider)
    try:
        view = mgr.spawn("慢任务", title="慢任务")
        assert in_chat.wait(5.0)
        assert mgr.store.get_subagent(view["name"])["status"] == "running"
        interrupted = mgr.interrupt(view["name"], reason="父代理叫停")
        assert interrupted["status"] == "interrupted"
        release.set()
        wait_until(lambda: len(provider.calls) == 1)
        time.sleep(0.15)
        row = mgr.store.get_subagent(view["name"])
        assert row["status"] == "interrupted"
        assert row["error"] == "父代理叫停"
        assert mgr.list_approvals() == []
        assert mgr.result(view["name"])["accepted"] is False
        # No late completion overwrote the interrupted state; retry is possible.
        assert mgr.retry(view["name"])["status"] in {"queued", "running"}
        _wait_status(mgr, view["name"], "waiting_parent_approval")
        approval = mgr.list_approvals(agent=view["name"])[0]
        assert "重试后的回答" in approval["result_preview"]
        assert mgr.store.get_subagent(view["name"])["attempt"] == 2
    finally:
        release.set()
        mgr.shutdown(stop_workers=True)
        reset_live_owners(workspace)


def test_pause_blocks_next_model_step_until_resume(workspace):
    call1_started = threading.Event()
    release_call1 = threading.Event()

    async def first_step(messages, tools):
        call1_started.set()
        await asyncio.to_thread(release_call1.wait, 5.0)
        return _tool_call("fs_list", {"path": "docs"})

    provider = ScriptedProvider([first_step, _answer("列目录完成")])
    mgr = _manager(workspace, provider)
    try:
        view = mgr.spawn("列出 docs 目录", title="列目录")
        assert call1_started.wait(5.0)
        paused = mgr.pause(view["name"], actor="parent")
        assert paused["status"] == "waiting"
        release_call1.set()
        # The tool runs, then the next model step blocks on the pause.
        wait_until(lambda: len(provider.calls) == 1)
        time.sleep(0.2)
        assert len(provider.calls) == 1
        assert mgr.store.get_subagent(view["name"])["status"] == "waiting"
        resumed = mgr.resume(view["name"])
        assert resumed["status"] == "running"
        _wait_status(mgr, view["name"], "waiting_parent_approval")
        assert len(provider.calls) == 2
        approval = mgr.list_approvals()[0]
        assert mgr.decide(approval["approval_id"], True, actor="parent")["subagent"]["status"] == "approved"
    finally:
        release_call1.set()
        mgr.shutdown(stop_workers=True)
        reset_live_owners(workspace)


def test_steer_is_injected_into_running_agent_loop(workspace):
    call1_started = threading.Event()
    release_call1 = threading.Event()

    async def first_step(messages, tools):
        call1_started.set()
        await asyncio.to_thread(release_call1.wait, 5.0)
        return _tool_call("fs_list", {"path": "docs"})

    provider = ScriptedProvider([first_step, _answer("按追加指令只看 docs")])
    mgr = _manager(workspace, provider)
    try:
        view = mgr.spawn("看看工作区", title="查看")
        assert call1_started.wait(5.0)
        sent = mgr.send_message(view["name"], "只看 docs 目录，不要读其他文件")
        assert sent["delivered"] is True
        release_call1.set()
        _wait_status(mgr, view["name"], "waiting_parent_approval")
        # The steer arrived as a user message before the second model step.
        assert "只看 docs 目录" in _flat_text(provider.calls[1]["messages"])
        messages = mgr.get(view["name"])["messages"]
        assert len(messages) == 1
        assert messages[0]["kind"] == "steer"
        assert messages[0]["delivered_at"] is not None
        actions = [row["action"] for row in mgr.audit(agent=view["name"], limit=100)]
        assert "message.steer" in actions and "message.delivered" in actions
        approval = mgr.list_approvals()[0]
        assert mgr.decide(approval["approval_id"], True, actor="parent")["subagent"]["status"] == "approved"
    finally:
        release_call1.set()
        mgr.shutdown(stop_workers=True)
        reset_live_owners(workspace)


def test_agent_loop_failure_becomes_failed_child_and_is_retryable(workspace):
    attempts = {"n": 0}

    def script(messages, tools):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("provider exploded")
        return _answer("重试成功")

    provider = ScriptedProvider([script])
    mgr = _manager(workspace, provider)
    try:
        view = mgr.spawn("易失败任务", title="失败")
        _wait_status(mgr, view["name"], "failed")
        row = mgr.store.get_subagent(view["name"])
        assert "ERR_AGENT_LOOP" in row["error"] or "provider exploded" in row["error"]
        assert mgr.list_approvals() == []
        assert mgr.result(view["name"])["accepted"] is False
        retried = mgr.retry(view["name"], feedback="再试一次")
        assert retried["status"] in {"queued", "running"}
        _wait_status(mgr, view["name"], "waiting_parent_approval")
        approval = mgr.list_approvals(agent=view["name"])[0]
        assert "重试成功" in approval["result_preview"]
        assert mgr.decide(approval["approval_id"], True, actor="parent")["subagent"]["status"] == "approved"
    finally:
        mgr.shutdown(stop_workers=True)
        reset_live_owners(workspace)
