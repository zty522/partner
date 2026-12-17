"""Native asynchronous subagents: manager lifecycle, approval gate, audit.

Real :class:`SubagentStore` (SQLite under ``<tmp>/state/subagents``) + real
``SessionLog`` for parent/child sessions + the controllable
:class:`FakeRunner` runner seam (no LLM, no network).  The default
``AgentLoopRunner`` is covered in ``test_subagents_runner.py``.
"""

from __future__ import annotations

import threading
import time

import pytest

from partner.session.log import SessionLog
from partner.subagents import (
    ACTIVE_STATES,
    SETTLED_STATES,
    HumanApprovalRequired,
    RunnerResult,
    SubagentError,
    SubagentLimitError,
    SubagentManager,
    SubagentStateError,
    reset_live_owners,
)
from test_subagents_support import FakeRunner, finish_child, spawn_and_wait_running, wait_until


@pytest.fixture()
def runner():
    return FakeRunner()


@pytest.fixture()
def manager(tmp_path, runner):
    mgr = SubagentManager(tmp_path, runner=runner, max_active=8)
    yield mgr
    runner.release_all()
    mgr.shutdown(stop_workers=True)
    reset_live_owners(tmp_path)


def _status(manager, ref):
    row = manager.store.get_subagent(ref)
    return str(row.get("status")) if row else ""


# ---------------------------------------------------------------------------
# Parent stays free while children run
# ---------------------------------------------------------------------------


def test_parent_keeps_messaging_while_two_children_run(tmp_path, runner):
    mgr = SubagentManager(tmp_path, runner=runner, max_active=8)
    parent = SessionLog.create(tmp_path, title="parent")
    started = time.monotonic()
    a = mgr.spawn("调研 A", title="研究 A", parent="parent",
                  parent_session_id=parent.session_id, parent_agent="lead")
    b = mgr.spawn("调研 B", title="研究 B", parent="parent",
                  parent_session_id=parent.session_id, parent_agent="lead")
    # spawn is async: both calls returned before the runner was even released.
    assert time.monotonic() - started < 2.0
    assert a["status"] in {"queued", "running"}
    assert a["child_session_id"] != b["child_session_id"]
    runner.wait_started(a["name"])
    runner.wait_started(b["name"])
    wait_until(lambda: _status(mgr, a["name"]) == "running" and _status(mgr, b["name"]) == "running")

    # The parent conversation keeps going while both children run.
    parent.append("message/user", {"message_id": "msg_p1", "text": "我再补充一个问题"}, actor="user")
    record = mgr.parent_message(parent.session_id, "请优先看最新数据", session_log=parent)
    assert record["session_appended"] is True
    parent.append("message/assistant", {"message_id": "msg_p2", "text": "收到，已转给子 agent"}, actor="assistant")
    assert len(mgr.list_parent_messages(parent.session_id)) == 1
    events = parent.events()
    assert any(e.get("type") == "message/user" and "最新数据" in str(e.get("data", {})) for e in events), events

    # Parent can still list, steer, and spawn while children run.
    listed = mgr.list_agents()
    assert {row["name"] for row in listed} == {a["name"], b["name"]}
    assert all(row["status"] == "running" for row in listed)
    for child in (a, b):
        sent = mgr.send_message(child["name"], f"追加指令给 {child['name']}")
        assert sent["delivered"] is True
    wait_until(lambda: runner.steers[a["name"]] and runner.steers[b["name"]])
    assert runner.steers[a["name"]] == [f"追加指令给 {a['name']}"]
    assert runner.steers[b["name"]] == [f"追加指令给 {b['name']}"]
    assert _status(mgr, a["name"]) == "running"
    assert _status(mgr, b["name"]) == "running"

    c = mgr.spawn("调研 C", title="研究 C", parent="parent",
                  parent_session_id=parent.session_id, parent_agent="lead")
    assert c["status"] in {"queued", "running"}
    runner.wait_started(c["name"])
    assert _status(mgr, a["name"]) == "running" and _status(mgr, b["name"]) == "running"

    # finish A only: B keeps running, parent still not blocked
    finish_child(mgr, runner, a["name"])
    assert _status(mgr, a["name"]) == "waiting_parent_approval"
    assert _status(mgr, b["name"]) == "running"
    # approvals are queued for the parent without blocking the child or parent
    pending = mgr.list_approvals()
    assert [row["agent_name"] for row in pending] == [a["name"]]
    # `wait_agent` was never called; both children remain inspectable.
    runner.release_all()
    wait_until(lambda: _status(mgr, b["name"]) == "waiting_parent_approval")
    wait_until(lambda: _status(mgr, c["name"]) == "waiting_parent_approval")
    assert _status(mgr, a["name"]) == "waiting_parent_approval"
    runner.release_all()
    mgr.cancel(a["name"])
    mgr.cancel(b["name"])
    mgr.cancel(c["name"])
    mgr.shutdown(stop_workers=True)
    reset_live_owners(tmp_path)


# ---------------------------------------------------------------------------
# Parent approval gate
# ---------------------------------------------------------------------------


def test_child_completion_waits_for_parent_approval_and_is_not_silently_accepted(manager, runner):
    view = spawn_and_wait_running(manager, runner, "统计文件", title="统计", parent_session_id="sess_p")
    # While running: no approval, not accepted.
    assert manager.list_approvals() == []
    assert manager.result(view["name"])["accepted"] is False

    row = finish_child(manager, runner, view["name"])
    assert row["status"] == "waiting_parent_approval"
    pending = manager.list_approvals()
    assert len(pending) == 1
    approval = pending[0]
    assert approval["agent_name"] == view["name"]
    assert approval["kind"] == "completion"
    assert approval["requires_human"] is False
    assert approval["status"] == "pending"
    assert "完成" in approval["result_preview"]
    # NOT accepted until the parent explicitly approves.
    result = manager.result(view["name"])
    assert result["accepted"] is False
    assert result["approval_decision"] == ""

    # Parent decision is recorded with who/when/why/result.
    decided = manager.decide(
        approval["approval_id"], True, actor="parent", reason="结论符合要求",
        decided_by="lead",
    )
    assert decided["idempotent"] is False
    assert decided["approval"]["status"] == "approved"
    assert decided["approval"]["decided_by"] == "lead"
    assert decided["approval"]["decision_role"] == "parent"
    assert decided["approval"]["decision_reason"] == "结论符合要求"
    assert decided["approval"]["decided_at"] is not None
    assert decided["subagent"]["status"] == "approved"
    assert decided["subagent"]["approval_decision"] == "approved"
    result = manager.result(view["name"])
    assert result["accepted"] is True
    assert "完成" in result["result_text"]
    assert "完成" in result["result"]["text"]
    assert manager.list_approvals() == []
    assert [row["approval_id"] for row in manager.list_approvals(status="approved")] == [approval["approval_id"]]

    # Same decision repeated is idempotent; opposite decision is refused.
    again = manager.decide(approval["approval_id"], True, actor="parent")
    assert again["idempotent"] is True and again["subagent"]["status"] == "approved"
    with pytest.raises(SubagentError) as excinfo:
        manager.decide(approval["approval_id"], False, actor="parent")
    assert excinfo.value.code == "ERR_APPROVAL_STATE"
    assert manager.result(view["name"])["accepted"] is True

    # Approved child can be closed -> done.
    closed = manager.close(view["name"])
    assert closed["status"] == "done"
    assert manager.close(view["name"])["status"] == "done"  # idempotent


def test_wake_hook_queues_parent_approval_without_blocking(tmp_path, runner):
    woken = []
    mgr = SubagentManager(tmp_path, runner=runner, wake_hook=woken.append)
    try:
        view = spawn_and_wait_running(
            mgr, runner, "长任务", title="长任务",
            parent_session_id="sess_idle_parent", parent_agent="lead",
        )
        # Nothing is woken while the child is still running.
        assert woken == []
        finish_child(mgr, runner, view["name"])
        wait_until(lambda: len(woken) == 1)
        wake = woken[0]
        assert wake["agent_name"] == view["name"]
        assert wake["parent_session_id"] == "sess_idle_parent"
        assert wake["parent_agent"] == "lead"
        assert wake["status"] == "pending"
        assert wake["requires_human"] is False
        # Wake hook is audited; the approval remains pending until decided.
        actions = [row["action"] for row in mgr.audit(agent=view["name"], limit=100)]
        assert "parent.wake" in actions
        assert len(mgr.list_approvals()) == 1
    finally:
        runner.release_all()
        mgr.shutdown(stop_workers=True)


def test_failing_wake_hook_does_not_lose_the_approval(tmp_path, runner):
    def boom(_view):
        raise RuntimeError("parent inbox unavailable")

    mgr = SubagentManager(tmp_path, runner=runner, wake_hook=boom)
    try:
        view = spawn_and_wait_running(mgr, runner, "任务", title="任务")
        finish_child(mgr, runner, view["name"])
        assert len(mgr.list_approvals()) == 1
        actions = [row["action"] for row in mgr.audit(agent=view["name"], limit=100)]
        assert "parent.wake.failed" in actions
        decided = mgr.decide(view["name"], True, actor="parent")
        assert decided["subagent"]["status"] == "approved"
    finally:
        runner.release_all()
        mgr.shutdown(stop_workers=True)


def test_reject_with_feedback_continues_child_then_approve(manager, runner):
    view = spawn_and_wait_running(manager, runner, "写一份摘要", title="摘要", parent_session_id="sess_p")
    finish_child(manager, runner, view["name"])
    approval = manager.list_approvals()[0]

    # Reject + feedback + continue: attempt 2 starts with the feedback.
    runner.block(view["name"])  # attempt 2 blocks so we can inspect it
    rejected = manager.decide(
        approval["approval_id"], False, actor="parent",
        reason="缺少数据来源", feedback="请补充数据来源和日期",
        continue_child=True,
    )
    assert rejected["approval"]["status"] == "rejected"
    assert rejected["approval"]["feedback"] == "请补充数据来源和日期"
    assert rejected["continued"] is True
    assert rejected["subagent"]["status"] in {"queued", "running"}
    runner.wait_started(view["name"])
    wait_until(lambda: len(runner.tasks[view["name"]]) == 2)
    task2 = runner.tasks[view["name"]][1]
    assert task2.attempt == 2
    assert task2.feedback == ["请补充数据来源和日期"]
    assert task2.prompt == "写一份摘要"

    # attempt 2 completes -> a fresh approval is queued; old one stays rejected.
    finish_child(manager, runner, view["name"])
    pending = manager.list_approvals()
    assert len(pending) == 1 and pending[0]["approval_id"] != approval["approval_id"]
    assert [a["approval_id"] for a in manager.list_approvals(status="rejected")] == [approval["approval_id"]]
    approved = manager.decide(pending[0]["approval_id"], True, actor="parent")
    assert approved["subagent"]["status"] == "approved"
    assert approved["subagent"]["attempt"] == 2
    actions = [row["action"] for row in manager.audit(agent=view["name"], limit=200)]
    for expected in ("spawn", "start", "waiting_parent_approval", "approval.requested",
                     "approval.decided", "rejected", "feedback", "continue", "approved"):
        assert expected in actions, (expected, actions)


def test_reject_without_continue_keeps_rejected_and_can_close_or_continue(manager, runner):
    a = spawn_and_wait_running(manager, runner, "任务甲", title="甲")
    finish_child(manager, runner, a["name"])
    approval_a = manager.list_approvals()[0]
    rejected = manager.decide(approval_a["approval_id"], False, actor="parent",
                              reason="方向不对", feedback="换一个角度")
    assert rejected["subagent"]["status"] == "rejected"
    assert rejected["continued"] is False
    result = manager.result(a["name"])
    assert result["accepted"] is False
    assert result["approval_decision"] == "rejected"
    assert result["feedback"] == "换一个角度"
    assert manager.close(a["name"])["status"] == "done"

    # Rejected child can also be continued later; recorded feedback is reused.
    b = spawn_and_wait_running(manager, runner, "任务乙", title="乙")
    finish_child(manager, runner, b["name"])
    approval_b = manager.list_approvals(agent=b["name"])[0]
    manager.decide(approval_b["approval_id"], False, actor="parent", feedback="请引用原文")
    runner.block(b["name"])
    continued = manager.continue_child(b["name"])
    assert continued["status"] in {"queued", "running"}
    runner.wait_started(b["name"])
    wait_until(lambda: len(runner.tasks[b["name"]]) == 2)
    assert runner.tasks[b["name"]][1].feedback == ["请引用原文"]
    finish_child(manager, runner, b["name"])
    pending = manager.list_approvals(agent=b["name"])
    assert len(pending) == 1
    assert manager.decide(pending[0]["approval_id"], True, actor="parent")["subagent"]["status"] == "approved"


def test_high_risk_result_requires_human_not_parent(tmp_path, runner):
    mgr = SubagentManager(tmp_path, runner=runner)
    try:
        view = spawn_and_wait_running(mgr, runner, "清理旧文件", title="清理",
                                      metadata={"high_risk": True}, parent_session_id="sess_p")
        finish_child(mgr, runner, view["name"])
        pending = mgr.list_approvals()
        assert len(pending) == 1
        approval = pending[0]
        assert approval["requires_human"] is True
        assert approval["kind"] == "high_risk"
        assert "human" in approval["reason"]
        assert mgr.result(view["name"])["requires_human"] is True
        assert mgr.result(view["name"])["accepted"] is False

        # Parent-role decision is refused and audited; nothing changes.
        with pytest.raises(HumanApprovalRequired) as excinfo:
            mgr.decide(approval["approval_id"], True, actor="parent", reason="父代理想批准")
        assert excinfo.value.code == "ERR_HUMAN_APPROVAL_REQUIRED"
        assert mgr.result(view["name"])["accepted"] is False
        assert len(mgr.list_approvals()) == 1
        actions = [row["action"] for row in mgr.audit(agent=view["name"], limit=100)]
        assert "approval.blocked" in actions

        # Human role settles it; decision records the human actor.
        decided = mgr.decide(approval["approval_id"], True, actor="human", decided_by="operator",
                             reason="用户已确认清理列表")
        assert decided["approval"]["status"] == "approved"
        assert decided["approval"]["decided_by"] == "operator"
        assert decided["approval"]["decision_role"] == "human"
        assert decided["subagent"]["status"] == "approved"
        assert mgr.result(view["name"])["accepted"] is True
    finally:
        runner.release_all()
        mgr.shutdown(stop_workers=True)


def test_risk_policy_can_gate_any_result_and_errors_fail_closed(tmp_path, runner):
    calls = []

    def policy(task, result):
        calls.append((task.name, result.text))
        return "DANGER" in result.text

    mgr = SubagentManager(tmp_path, runner=runner, risk_policy=policy)
    try:
        view = spawn_and_wait_running(mgr, runner, "常规任务", title="常规")
        finish_child(mgr, runner, view["name"], RunnerResult(status="done", text="DANGER: rm -rf"))
        pending = mgr.list_approvals()
        assert pending[0]["requires_human"] is True
        assert calls and calls[0][0] == view["name"]
        with pytest.raises(HumanApprovalRequired):
            mgr.decide(pending[0]["approval_id"], True, actor="parent")
        assert mgr.decide(pending[0]["approval_id"], True, actor="human")["subagent"]["status"] == "approved"

        # A risk policy that raises fails closed (human required).
        def broken(task, result):
            raise ValueError("policy bug")

        mgr2 = SubagentManager(tmp_path / "ws2", runner=runner, risk_policy=broken)
        try:
            v2 = spawn_and_wait_running(mgr2, runner, "任务", title="任务")
            finish_child(mgr2, runner, v2["name"])
            app2 = mgr2.list_approvals()[0]
            assert app2["requires_human"] is True
            actions = [row["action"] for row in mgr2.audit(agent=v2["name"], limit=100)]
            assert "risk_policy.error" in actions
        finally:
            mgr2.shutdown(stop_workers=True)
    finally:
        runner.release_all()
        mgr.shutdown(stop_workers=True)


# ---------------------------------------------------------------------------
# Limits, tree naming, capacity
# ---------------------------------------------------------------------------


def test_tree_naming_max_depth_and_shared_max_active(tmp_path, runner):
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "subagents.json").write_text(
        '{"max_depth": 1, "max_active": 2}', encoding="utf-8")
    mgr = SubagentManager(tmp_path, runner=runner)
    try:
        assert mgr.max_depth == 1 and mgr.max_active == 2
        a = mgr.spawn("A", title="A", parent="lead", name="research")
        assert a["name"] == "lead/research"
        b = mgr.spawn("B", title="B", parent="parent")
        assert b["name"].startswith("parent/b-")
        runner.wait_started(a["name"])
        runner.wait_started(b["name"])
        wait_until(lambda: _status(mgr, a["name"]) == "running" and _status(mgr, b["name"]) == "running")

        # shared capacity: a third child (even under a different parent) is refused
        with pytest.raises(SubagentLimitError) as excinfo:
            mgr.spawn("C", title="C", parent="lead")
        assert excinfo.value.code == "ERR_SUBAGENT_MAX_ACTIVE"

        # maxDepth: child of a child would be depth 2 -> refused
        with pytest.raises(SubagentLimitError) as excinfo:
            mgr.spawn("grandchild", title="G", parent=a["name"], name="deep")
        assert excinfo.value.code == "ERR_SUBAGENT_MAX_DEPTH"
        # duplicate explicit name refused
        with pytest.raises(SubagentError) as excinfo:
            mgr.spawn("dup", title="dup", parent="lead", name="research")
        assert excinfo.value.code == "ERR_SUBAGENT_NAME_EXISTS"
        # invalid name segment refused
        with pytest.raises(SubagentError) as excinfo:
            mgr.spawn("bad", title="bad", parent="lead", name="Bad Name!")
        assert excinfo.value.code == "ERR_SUBAGENT_NAME"

        # cancelling one frees a slot
        mgr.cancel(b["name"])
        c = mgr.spawn("C", title="C", parent="lead")
        assert c["status"] in {"queued", "running"}
        runner.wait_started(c["name"])
        # completion frees the execution slot (waiting_parent_approval is not active)
        assert mgr.store.count_active() == 2
        finish_child(mgr, runner, a["name"])
        assert mgr.store.count_active() == 1
        d = mgr.spawn("D", title="D", parent="lead")
        runner.wait_started(d["name"])
        listed = {row["name"]: row["status"] for row in mgr.list_agents()}
        assert set(listed) == {a["name"], b["name"], c["name"], d["name"]}
        assert listed[b["name"]] == "cancelled"
        assert listed[a["name"]] == "waiting_parent_approval"
    finally:
        runner.release_all()
        mgr.shutdown(stop_workers=True)


def test_max_active_env_override_and_zero_depth_config(tmp_path, runner, monkeypatch):
    monkeypatch.setenv("PARTNER_SUBAGENT_MAX_ACTIVE", "3")
    mgr = SubagentManager(tmp_path, runner=runner)
    try:
        assert mgr.max_active == 3
        # depth config override at construction
        mgr2 = SubagentManager(tmp_path / "ws2", runner=runner, max_depth=0, max_active=1)
        try:
            with pytest.raises(SubagentLimitError) as excinfo:
                mgr2.spawn("any child", title="x")
            assert excinfo.value.code == "ERR_SUBAGENT_MAX_DEPTH"
        finally:
            mgr2.shutdown(stop_workers=True)
    finally:
        mgr.shutdown(stop_workers=True)


# ---------------------------------------------------------------------------
# Interrupt / cancel / retry / pause
# ---------------------------------------------------------------------------


def test_interrupt_is_retryable_and_idempotent(manager, runner):
    view = spawn_and_wait_running(manager, runner, "长任务", title="长任务")
    runner.block(view["name"])  # fresh gate in case of earlier attempt
    first = manager.interrupt(view["name"], reason="先别做了")
    assert first["status"] == "interrupted"
    assert first["error"] == "先别做了"
    runner.wait_finished(view["name"])
    time.sleep(0.05)
    # A late runner return must not overwrite the interrupted state.
    assert _status(manager, view["name"]) == "interrupted"
    second = manager.interrupt(view["name"])
    assert second["status"] == "interrupted"
    # Explicit wait sees it as settled.
    waited = manager.wait_agent(view["name"], timeout=0.5)
    assert waited["status"] == "interrupted" and waited["timed_out"] is False

    runner.block(view["name"])
    retried = manager.retry(view["name"], feedback="按新范围重试")
    assert retried["status"] in {"queued", "running"}
    runner.wait_started(view["name"])
    wait_until(lambda: len(runner.tasks[view["name"]]) == 2)
    assert runner.tasks[view["name"]][1].attempt == 2
    assert runner.tasks[view["name"]][1].feedback == ["按新范围重试"]
    finish_child(manager, runner, view["name"])
    approval = manager.list_approvals(agent=view["name"])[0]
    assert manager.decide(approval["approval_id"], True, actor="parent")["subagent"]["status"] == "approved"
    actions = [row["action"] for row in manager.audit(agent=view["name"], limit=200)]
    assert "interrupt" in actions and "retry" in actions


def test_interrupt_waiting_approval_withdraws_approval(manager, runner):
    view = spawn_and_wait_running(manager, runner, "任务", title="任务")
    finish_child(manager, runner, view["name"])
    approval = manager.list_approvals()[0]
    interrupted = manager.interrupt(view["name"], reason="父代理改变计划")
    assert interrupted["status"] == "interrupted"
    assert manager.list_approvals() == []
    old = manager.get_approval(approval["approval_id"])
    assert old["status"] == "withdrawn"
    with pytest.raises(SubagentError):
        manager.decide(approval["approval_id"], True, actor="human")
    # retry after interrupt from approval gate works
    runner.block(view["name"])
    assert manager.retry(view["name"])["status"] in {"queued", "running"}
    runner.wait_started(view["name"])
    finish_child(manager, runner, view["name"])
    assert len(manager.list_approvals()) == 1


def test_cancel_is_idempotent_withdraws_approval_and_blocks_messages(manager, runner):
    view = spawn_and_wait_running(manager, runner, "任务", title="任务")
    cancelled = manager.cancel(view["name"], reason="不需要了")
    assert cancelled["status"] == "cancelled"
    runner.wait_finished(view["name"])
    assert manager.cancel(view["name"])["status"] == "cancelled"  # idempotent
    with pytest.raises(SubagentStateError):
        manager.send_message(view["name"], "还在吗")
    # cancelled is terminal: retry/pause are refused, interrupt is a no-op
    with pytest.raises(SubagentStateError):
        manager.retry(view["name"])
    with pytest.raises(SubagentStateError):
        manager.pause(view["name"])
    assert manager.interrupt(view["name"])["status"] == "cancelled"

    # cancelling a child waiting for approval withdraws the pending approval
    waiting = spawn_and_wait_running(manager, runner, "待审批任务", title="待审批")
    finish_child(manager, runner, waiting["name"])
    approval = manager.list_approvals(agent=waiting["name"])[0]
    manager.cancel(waiting["name"])
    assert manager.list_approvals(agent=waiting["name"]) == []
    assert manager.get_approval(approval["approval_id"])["status"] == "withdrawn"
    with pytest.raises(SubagentError):
        manager.decide(approval["approval_id"], True, actor="human")

    # approved results are never retracted by a late cancel
    done = spawn_and_wait_running(manager, runner, "已完成任务", title="完成")
    finish_child(manager, runner, done["name"])
    approval2 = manager.list_approvals(agent=done["name"])[0]
    manager.decide(approval2["approval_id"], True, actor="parent")
    assert manager.cancel(done["name"])["status"] == "approved"
    assert manager.result(done["name"])["accepted"] is True
    assert manager.close(done["name"])["status"] == "done"
    assert manager.cancel(done["name"])["status"] == "done"


def test_pause_resume_and_state_errors(manager, runner):
    view = spawn_and_wait_running(manager, runner, "任务", title="任务")
    paused = manager.pause(view["name"], actor="parent")
    assert paused["status"] == "waiting"
    assert manager.pause(view["name"])["status"] == "waiting"  # idempotent
    resumed = manager.resume(view["name"])
    assert resumed["status"] == "running"
    assert manager.resume(view["name"])["status"] == "running"  # idempotent
    finish_child(manager, runner, view["name"])
    with pytest.raises(SubagentStateError):
        manager.pause(view["name"])
    with pytest.raises(SubagentStateError):
        manager.resume(view["name"])
    # close refuses children that still need a decision
    with pytest.raises(SubagentStateError):
        manager.close(view["name"])
    # retry/pause state errors on terminal approved child
    approval = manager.list_approvals()[0]
    manager.decide(approval["approval_id"], True, actor="parent")
    with pytest.raises(SubagentStateError):
        manager.retry(view["name"])
    # interrupt on a terminal approved child is an idempotent no-op
    assert manager.interrupt(view["name"])["status"] == "approved"
    assert manager.cancel(view["name"])["status"] == "approved"


def test_send_message_queues_when_child_waits_for_approval_and_delivers_on_continue(manager, runner):
    view = spawn_and_wait_running(manager, runner, "任务", title="任务")
    finish_child(manager, runner, view["name"])
    queued = manager.send_message(view["name"], "补充：请用表格")
    assert queued["delivered"] is False and queued["message"]["id"] > 0
    approval = manager.list_approvals()[0]
    runner.block(view["name"])
    manager.decide(approval["approval_id"], False, actor="parent",
                   feedback="改为横向对比", continue_child=True)
    runner.wait_started(view["name"])
    wait_until(lambda: len(runner.tasks[view["name"]]) == 2)
    task = runner.tasks[view["name"]][1]
    # both the queued steer and the rejection feedback are delivered
    assert task.feedback == ["补充：请用表格", "改为横向对比"]
    finish_child(manager, runner, view["name"])
    assert manager.decide(view["name"], True, actor="parent")["subagent"]["status"] == "approved"


def test_wait_agent_is_explicit_and_times_out(manager, runner):
    view = spawn_and_wait_running(manager, runner, "任务", title="任务")
    waited = manager.wait_agent(view["name"], timeout=0.05)
    assert waited["timed_out"] is True
    assert waited["status"] == "running"
    # Only the explicit wait blocks; child can still be inspected meanwhile.
    assert _status(manager, view["name"]) == "running"
    runner.release_agent(view["name"])
    waited = manager.wait_agent(view["name"], timeout=3.0)
    assert waited["timed_out"] is False
    assert waited["status"] == "waiting_parent_approval"
    assert waited["approval_id"]
    # Unknown agent -> not found (not a silent timeout).
    with pytest.raises(SubagentError) as excinfo:
        manager.wait_agent("parent/missing", timeout=0.01)
    assert excinfo.value.code == "ERR_SUBAGENT_NOT_FOUND"


# ---------------------------------------------------------------------------
# Restart recovery / orphan reclaim
# ---------------------------------------------------------------------------


def test_restart_recovery_reclaims_orphans_and_keeps_approval_queue(tmp_path, runner):
    mgr = SubagentManager(tmp_path, runner=runner, max_active=8)
    running_child = spawn_and_wait_running(mgr, runner, "运行中被重启", title="运行中")
    waiting_child = spawn_and_wait_running(mgr, runner, "已完成待审批", title="待审批")
    finish_child(mgr, runner, waiting_child["name"])
    pending_before = mgr.list_approvals()
    assert len(pending_before) == 1
    old_approval_id = pending_before[0]["approval_id"]

    # Simulate an abrupt process death: manager unregisters, no graceful close.
    mgr.crash()
    runner.release_all()  # let the old worker thread finish; its result must be ignored
    time.sleep(0.1)

    # A new process/manager starts on the same workspace and reclaims orphans.
    mgr2 = SubagentManager(tmp_path, runner=runner, max_active=8)
    try:
        reclaimed = mgr2.store.get_subagent(running_child["name"])
        assert reclaimed["status"] == "interrupted"
        assert "orphaned" in reclaimed["error"]
        recovered = mgr2.get(running_child["name"])
        assert any(row["action"] == "recover.orphan" for row in recovered["audit"])
        # The child waiting for approval is NOT an orphan: approval queue survives.
        waiting_row = mgr2.store.get_subagent(waiting_child["name"])
        assert waiting_row["status"] == "waiting_parent_approval"
        assert [row["approval_id"] for row in mgr2.list_approvals()] == [old_approval_id]
        # The approval can be decided after restart and the result accepted.
        decided = mgr2.decide(old_approval_id, True, actor="parent", reason="重启后审批")
        assert decided["subagent"]["status"] == "approved"
        # The reclaimed child can be retried.
        runner.block(running_child["name"])
        retried = mgr2.retry(running_child["name"], feedback="重启后继续")
        assert retried["status"] in {"queued", "running"}
        runner.wait_started(running_child["name"])
        finish_child(mgr2, runner, running_child["name"])
        approval = mgr2.list_approvals(agent=running_child["name"])[0]
        assert mgr2.decide(approval["approval_id"], True, actor="parent")["subagent"]["status"] == "approved"
    finally:
        runner.release_all()
        mgr2.shutdown(stop_workers=True)
        mgr.shutdown(stop_workers=True)

    # Third manager: nothing left to reclaim, and audit persisted across restarts.
    mgr3 = SubagentManager(tmp_path, runner=runner)
    try:
        actions = [row["action"] for row in mgr3.audit(limit=500)]
        assert "recover.orphan" in actions and "spawn" in actions
        assert mgr3.store.count_active() == 0
    finally:
        mgr3.shutdown(stop_workers=True)


def test_two_live_managers_do_not_reclaim_each_others_children(tmp_path, runner):
    """A sibling manager in the same process must not steal live rows."""
    mgr = SubagentManager(tmp_path, runner=runner)
    sibling = SubagentManager(tmp_path, runner=runner)
    try:
        view = spawn_and_wait_running(mgr, runner, "任务", title="任务")
        sibling.recover()
        assert _status(sibling, view["name"]) == "running"
        assert sibling.store.recover_orphans([mgr._owner_id]) == []
        finish_child(mgr, runner, view["name"])
        assert _status(sibling, view["name"]) == "waiting_parent_approval"
    finally:
        runner.release_all()
        mgr.shutdown(stop_workers=True)
        sibling.shutdown(stop_workers=True)


# ---------------------------------------------------------------------------
# Audit + isolation
# ---------------------------------------------------------------------------


def test_audit_trail_is_complete_redacted_and_durable(tmp_path, runner):
    mgr = SubagentManager(tmp_path, runner=runner)
    try:
        view = spawn_and_wait_running(
            mgr, runner, "审计任务", title="审计",
            parent_session_id="sess_p", parent_agent="lead",
            metadata={"api_key": "sk-should-not-leak", "note": "visible"},
        )
        mgr.send_message(view["name"], "steer text")
        wait_until(lambda: runner.steers.get(view["name"]) == ["steer text"])
        mgr.pause(view["name"])
        mgr.resume(view["name"])
        mgr.interrupt(view["name"], reason="stop for now")
        runner.wait_finished(view["name"])
        runner.block(view["name"])
        mgr.retry(view["name"], feedback="retry text")
        runner.wait_started(view["name"])
        finish_child(mgr, runner, view["name"])
        approval = mgr.list_approvals()[0]
        mgr.decide(approval["approval_id"], True, actor="parent", reason="ok")
        mgr.close(view["name"])

        audits = mgr.audit(agent=view["name"], limit=500)
        actions = [row["action"] for row in audits]
        for expected in (
            "spawn", "start", "message.steer", "message.delivered", "pause", "resume",
            "interrupt", "retry", "waiting_parent_approval", "approval.requested",
            "approval.decided", "approved", "close",
        ):
            assert expected in actions, (expected, actions)
        spawn_row = next(row for row in audits if row["action"] == "spawn")
        spawn_detail = spawn_row["detail"]
        assert spawn_row["actor"] == "parent"
        assert spawn_row["agent_name"] == view["name"]
        assert spawn_detail["parent_session_id"] == "sess_p"
        assert spawn_detail["metadata"]["api_key"] == "***"
        assert spawn_detail["metadata"]["note"] == "visible"
        # Approval entry records who/when/why.
        decision = next(row for row in audits if row["action"] == "approval.decided")
        assert decision["detail"]["decision"] == "approved"
        assert decision["detail"]["role"] == "parent"
        assert decision["detail"]["reason"] == "ok"

        # Durability: a fresh store reads the same audit trail from SQLite.
        from partner.subagents import SubagentStore

        store2 = SubagentStore(tmp_path)
        actions2 = [row["action"] for row in store2.list_audit(agent_name=view["name"], limit=500)]
        assert actions2 == actions
    finally:
        runner.release_all()
        mgr.shutdown(stop_workers=True)


def test_children_have_isolated_sessions_tasks_and_context(manager, runner):
    a = spawn_and_wait_running(manager, runner, "任务 A 的内容", title="A", parent_session_id="sess_p")
    b = spawn_and_wait_running(manager, runner, "任务 B 的内容", title="B", parent_session_id="sess_p")
    assert a["child_session_id"] != b["child_session_id"]
    for view in (a, b):
        session_dir = manager.workspace / "sessions" / view["child_session_id"]
        assert session_dir.is_dir()
        session = SessionLog.open(manager.workspace, view["child_session_id"])
        assert session.events(), "child session log should contain session/created"
    # The independent task payloads are never shared between siblings.
    wait_until(lambda: len(runner.tasks[a["name"]]) == 1 and len(runner.tasks[b["name"]]) == 1)
    assert runner.tasks[a["name"]][0].prompt == "任务 A 的内容"
    assert runner.tasks[b["name"]][0].prompt == "任务 B 的内容"
    assert runner.tasks[a["name"]][0].subagent_id != runner.tasks[b["name"]][0].subagent_id
    assert runner.tasks[a["name"]][0].child_session_id == a["child_session_id"]
    detail = manager.get(a["name"])
    assert detail["subagent"]["name"] == a["name"]
    assert detail["messages"] == []
    assert detail["audit"][0]["action"] == "spawn"
    # parent-message inbox is per parent session, never mixed into child sessions
    manager.parent_message("sess_p", "parent note")
    assert [m["text"] for m in manager.list_parent_messages("sess_p")] == ["parent note"]
    assert manager.list_parent_messages("sess_other") == []


def test_snapshot_and_parent_aggregation(manager, runner):
    a = spawn_and_wait_running(manager, runner, "A", title="A", parent_session_id="sess_p", parent_agent="lead")
    b = spawn_and_wait_running(manager, runner, "B", title="B", parent_session_id="sess_p", parent_agent="lead")
    snap = manager.snapshot(parent_session_id="sess_p")
    assert {row["name"] for row in snap["subagents"]} == {a["name"], b["name"]}
    assert snap["capacity"]["active"] == 2
    assert snap["capacity"]["max_active"] == manager.max_active
    parent = snap["parents"][0]
    assert parent["name"] == "parent" and parent["working"] is True
    assert parent["active_children"] == 2 and parent["children"] == 2
    assert snap["approvals"] == []
    finish_child(manager, runner, a["name"])
    snap2 = manager.snapshot(parent_session_id="sess_p")
    parent2 = snap2["parents"][0]
    # b is still running -> the parent line stays "working" while a awaits approval.
    assert _status(manager, b["name"]) == "running"
    assert parent2["working"] is True
    assert parent2["active_children"] == 1 and parent2["waiting_approval"] == 1
    assert snap2["approvals"] and snap2["approvals"][0]["agent_name"] == a["name"]
    runner.release_agent(b["name"])
    wait_until(lambda: _status(manager, b["name"]) == "waiting_parent_approval")
    snap3 = manager.snapshot(parent_session_id="sess_p")
    assert snap3["parents"][0]["working"] is False
    # server_time / states are exposed for the HUD
    assert isinstance(snap2["server_time"], float)
    assert "waiting_parent_approval" in snap2["states"]
    assert ACTIVE_STATES == {"queued", "running", "waiting"}
    assert "waiting_parent_approval" in SETTLED_STATES


# ---------------------------------------------------------------------------
# Concurrency + retry capacity
# ---------------------------------------------------------------------------


def test_concurrent_approve_and_cancel_produce_one_consistent_outcome(manager, runner):
    view = spawn_and_wait_running(manager, runner, "并发任务", title="并发")
    finish_child(manager, runner, view["name"])
    approval = manager.list_approvals()[0]
    barrier = threading.Barrier(2)
    outcome = {}

    def do_decide():
        barrier.wait(3.0)
        try:
            outcome["decide"] = manager.decide(
                approval["approval_id"], True, actor="parent", reason="并发批准")["subagent"]["status"]
        except SubagentError as exc:
            outcome["decide_error"] = exc.code

    def do_cancel():
        barrier.wait(3.0)
        outcome["cancel"] = manager.cancel(view["name"], reason="并发取消")["status"]

    threads = [threading.Thread(target=do_decide), threading.Thread(target=do_cancel)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5.0)
    assert not any(thread.is_alive() for thread in threads)

    row = manager.store.get_subagent(view["name"])
    approval_now = manager.get_approval(approval["approval_id"])
    assert row["status"] in {"approved", "cancelled"}
    assert approval_now["status"] in {"approved", "withdrawn"}
    assert manager.list_approvals() == []  # never left pending
    if row["status"] == "approved":
        # decide won the race; cancel was a no-op that reports the real state
        assert approval_now["status"] == "approved"
        assert outcome.get("decide") == "approved"
        assert outcome.get("cancel") == "approved"
        assert manager.result(view["name"])["accepted"] is True
    else:
        # cancel withdrew the approval first; the decision was refused, not half-applied
        assert approval_now["status"] == "withdrawn"
        assert "decide_error" in outcome
        assert outcome.get("cancel") == "cancelled"
        assert manager.result(view["name"])["accepted"] is False


def test_concurrent_double_cancel_is_idempotent(manager, runner):
    view = spawn_and_wait_running(manager, runner, "取消任务", title="取消")
    barrier = threading.Barrier(2)
    results = []

    def do_cancel():
        barrier.wait(3.0)
        results.append(manager.cancel(view["name"])["status"])

    threads = [threading.Thread(target=do_cancel) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5.0)
    assert results == ["cancelled", "cancelled"]
    assert _status(manager, view["name"]) == "cancelled"
    cancels = [row for row in manager.audit(agent=view["name"], limit=100) if row["action"] == "cancel"]
    assert len(cancels) == 1  # only the winner wrote the cancel audit row


def test_retry_respects_shared_capacity_and_can_resume_after_slot_frees(tmp_path, runner):
    mgr = SubagentManager(tmp_path, runner=runner, max_active=1)
    try:
        first = spawn_and_wait_running(mgr, runner, "第一个", title="一")
        mgr.interrupt(first["name"])  # frees the slot; retryable
        runner.wait_finished(first["name"])
        second = mgr.spawn("第二个", title="二")
        runner.wait_started(second["name"])
        wait_until(lambda: _status(mgr, second["name"]) == "running")
        with pytest.raises(SubagentLimitError) as excinfo:
            mgr.retry(first["name"])
        assert excinfo.value.code == "ERR_SUBAGENT_MAX_ACTIVE"
        assert _status(mgr, first["name"]) == "interrupted"  # unchanged on refusal
        mgr.cancel(second["name"])
        runner.block(first["name"])
        retried = mgr.retry(first["name"], feedback="有位置了")
        assert retried["status"] in {"queued", "running"}
        runner.wait_started(first["name"])
        finish_child(mgr, runner, first["name"])
        assert _status(mgr, first["name"]) == "waiting_parent_approval"
    finally:
        runner.release_all()
        mgr.shutdown(stop_workers=True)
        reset_live_owners(tmp_path)
