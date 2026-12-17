"""Parent tool bridge (``partner.subagents.tools``) + manager mapping.

Covers descriptor validity, non-blocking ``spawn_subagent``, steering,
explicit ``wait_agent``, permission mapping for approve/reject, high-risk
human-only gate, and execution through the real Partner ``ToolPipeline``.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from partner.subagents import SubagentManager, reset_live_owners
from partner.subagents.tools import PARENT_TOOL_CLASSES, SubagentToolContext, make_parent_tools
from partner.tools.descriptor import validate_descriptor
from partner.tools.pipeline import ToolCall, ToolPipeline
from partner.tools.registry import ToolRegistry
from test_subagents_support import FakeRunner, wait_until


def _call(name: str, arguments: dict, call_id: str = "call_1") -> ToolCall:
    return ToolCall(call_id=call_id, name=name, arguments=arguments, turn_id="turn_parent")


@pytest.fixture()
def tools_env(tmp_path):
    runner = FakeRunner()
    woken = []
    mgr = SubagentManager(tmp_path, runner=runner, wake_hook=woken.append, max_active=8)
    tools = make_parent_tools(
        mgr,
        parent_session_id="sess_parent",
        parent_agent="lead",
        parent_name="parent",
        actor="parent",
    )
    by_name = {tool.name: tool for tool in tools}
    yield mgr, runner, by_name, woken
    runner.release_all()
    mgr.shutdown(stop_workers=True)
    reset_live_owners(tmp_path)


def test_parent_tool_descriptors_are_valid_and_complete():
    names = [cls.descriptor.name for cls in PARENT_TOOL_CLASSES]
    assert names == [
        "spawn_subagent", "send_message", "interrupt_agent", "cancel_agent",
        "wait_agent", "list_agents", "approve_subagent",
    ]
    for cls in PARENT_TOOL_CLASSES:
        descriptor = cls.descriptor
        assert validate_descriptor(descriptor) == [], descriptor
        assert descriptor.side_effects == "read"
        assert descriptor.requires_approval is False
        assert "subagent" in descriptor.tags
    # Only wait_agent may block; its descriptor timeout covers the wait budget.
    assert {cls.descriptor.name: cls.descriptor.timeout_seconds for cls in PARENT_TOOL_CLASSES}["wait_agent"] >= 120.0


def test_spawn_tool_is_non_blocking_and_list_steer_wait_work(tools_env):
    mgr, runner, tools, woken = tools_env
    spawn = tools["spawn_subagent"]
    # ToolPipeline execution path (async execute -> ToolResult)
    registry = ToolRegistry()
    registry.register_many([spawn])
    pipeline = ToolPipeline(registry)
    result = asyncio.run(pipeline.call(_call("spawn_subagent", {"prompt": "调研 A", "title": "调研 A"})))
    assert result.ok is True
    meta = result.meta
    assert meta["blocking"] is False
    name = meta["agent"]
    assert name.startswith("parent/")
    assert meta["status"] in {"queued", "running"}
    runner.wait_started(name)
    wait_until(lambda: mgr.store.get_subagent(name)["status"] == "running")

    listed = tools["list_agents"].run(_call("list_agents", {}))
    assert listed.ok is True
    assert listed.meta["count"] == 1
    assert listed.meta["agents"][0]["name"] == name

    steered = tools["send_message"].run(_call("send_message", {"agent": name, "text": "补充要求"}))
    assert steered.ok is True and steered.meta["delivered"] is True
    wait_until(lambda: runner.steers.get(name) == ["补充要求"])

    # wait_agent blocks explicitly in a worker thread until approval is queued.
    box = {}
    waiter = threading.Thread(
        target=lambda: box.update(view=tools["wait_agent"].run(
            _call("wait_agent", {"agent": name, "timeout_seconds": 5}))),
        daemon=True,
    )
    waiter.start()
    wait_until(lambda: waiter.is_alive())
    runner.release_agent(name)
    waiter.join(5.0)
    assert not waiter.is_alive()
    waited = box["view"]
    assert waited.ok is True
    assert waited.meta["status"] == "waiting_parent_approval"
    assert waited.meta["timed_out"] is False
    assert waited.meta["approval_id"].startswith("sap_")
    wait_until(lambda: len(woken) == 1)

    # Parent approves through the tool; result becomes accepted.
    approved = tools["approve_subagent"].run(_call(
        "approve_subagent", {"approval_id": waited.meta["approval_id"], "approve": True, "reason": "通过"}))
    assert approved.ok is True
    assert approved.meta["decision"] == "approved"
    assert approved.meta["status"] == "approved"
    assert mgr.result(name)["accepted"] is True
    assert approved.meta["agent"] == name


def test_approve_tool_cannot_override_human_gate_and_cancel_interrupt_map(tools_env):
    mgr, runner, tools, woken = tools_env
    spawn = tools["spawn_subagent"]
    spawned = spawn.run(_call("spawn_subagent", {
        "prompt": "高风险操作", "title": "高风险", "metadata": {"high_risk": True},
    }))
    assert spawned.ok is True
    name = spawned.meta["agent"]
    runner.wait_started(name)
    runner.release_agent(name)
    wait_until(lambda: mgr.store.get_subagent(name)["status"] == "waiting_parent_approval")

    # Parent tool is refused; approval stays pending and requires a human.
    refused = tools["approve_subagent"].run(_call(
        "approve_subagent", {"approval_id": name, "approve": True}))
    assert refused.ok is False
    assert str(refused.error).startswith("ERR_HUMAN_APPROVAL_REQUIRED")
    assert len(mgr.list_approvals()) == 1
    approval = mgr.list_approvals()[0]
    assert approval["requires_human"] is True

    # Human decides through the manager/API role.
    decided = mgr.decide(approval["approval_id"], True, actor="human", decided_by="operator")
    assert decided["subagent"]["status"] == "approved"
    assert decided["approval"]["decision_role"] == "human"

    # interrupt + cancel + retry tool mapping
    second = tools["spawn_subagent"].run(_call("spawn_subagent", {"prompt": "任务二", "title": "任务二"}))
    assert second.ok is True
    name2 = second.meta["agent"]
    runner.wait_started(name2)
    interrupted = tools["interrupt_agent"].run(_call("interrupt_agent", {"agent": name2, "reason": "停"}))
    assert interrupted.ok is True and interrupted.meta["status"] == "interrupted"
    runner.wait_finished(name2)
    runner.block(name2)
    retried = mgr.retry(name2)
    assert retried["status"] in {"queued", "running"}
    runner.wait_started(name2)
    cancelled = tools["cancel_agent"].run(_call("cancel_agent", {"agent": name2}))
    assert cancelled.ok is True and cancelled.meta["status"] == "cancelled"
    assert tools["cancel_agent"].run(_call("cancel_agent", {"agent": name2})).meta["status"] == "cancelled"


def test_approve_tool_validates_arguments_and_reject_continue(tools_env):
    mgr, runner, tools, woken = tools_env
    spawned = tools["spawn_subagent"].run(_call("spawn_subagent", {"prompt": "写草稿", "title": "草稿"}))
    name = spawned.meta["agent"]
    runner.wait_started(name)
    runner.release_agent(name)
    wait_until(lambda: mgr.store.get_subagent(name)["status"] == "waiting_parent_approval")

    invalid = tools["approve_subagent"].run(_call("approve_subagent", {"approval_id": name, "approve": "yes"}))
    assert invalid.ok is False
    assert str(invalid.error).startswith("ERR_SUBAGENT_VALIDATION")

    runner.block(name)
    rejected = tools["approve_subagent"].run(_call("approve_subagent", {
        "approval_id": name, "approve": False, "reason": "不完整",
        "feedback": "请补充结论", "continue_child": True,
    }))
    assert rejected.ok is True
    assert rejected.meta["decision"] == "rejected"
    assert rejected.meta["continued"] is True
    assert rejected.meta["status"] in {"queued", "running"}
    runner.wait_started(name)
    wait_until(lambda: len(runner.tasks[name]) == 2)
    assert runner.tasks[name][1].feedback == ["请补充结论"]
    runner.release_agent(name)
    wait_until(lambda: mgr.store.get_subagent(name)["status"] == "waiting_parent_approval")

    listed = tools["list_agents"].run(_call("list_agents", {"status": "waiting_parent_approval"}))
    assert listed.ok is True
    assert any(row["name"] == name for row in listed.meta["agents"])


def test_tool_context_defaults_to_parent_session(tools_env):
    mgr, runner, tools, woken = tools_env
    context = SubagentToolContext(parent_session_id="sess_ctx", parent_agent="agent-x", parent_name="lead")
    spawn = type(tools["spawn_subagent"])(mgr, context)
    result = spawn.run(_call("spawn_subagent", {"prompt": "上下文任务", "title": "上下文"}))
    assert result.ok is True
    row = mgr.store.get_subagent(result.meta["agent"])
    assert row["parent_name"] == "lead"
    assert row["parent_session_id"] == "sess_ctx"
    assert row["parent_agent"] == "agent-x"
    assert result.meta["agent"].startswith("lead/")
    runner.wait_started(result.meta["agent"])
