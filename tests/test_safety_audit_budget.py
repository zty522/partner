"""Safety P2: hash-chained audit + budgets/rate limits + kill switch/cancel."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.safety.audit import AuditLog, anchor_path, audit_path
from partner.safety.budget import BudgetManager, KillSwitch
from partner.safety.policy import PolicyError
from partner.safety.service import SafetyService


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


# ---------------------------------------------------------------------------
# Audit chain
# ---------------------------------------------------------------------------


def test_audit_append_read_and_verify_chain(tmp_path):
    ws = _ws(tmp_path)
    log = AuditLog(ws)
    events = [log.append("safety.decision", actor="main", principal="main",
                         payload={"action": "fs.read", "effect": "allow", "seq": i})
              for i in range(3)]
    assert [event["seq"] for event in events] == [1, 2, 3]
    assert events[0]["prev_hash"] == ""
    assert events[1]["prev_hash"] == events[0]["hash"]
    assert events[2]["prev_hash"] == events[1]["hash"]
    assert all(len(event["hash"]) == 64 for event in events)
    read = log.read()
    assert len(read) == 3
    assert [event["seq"] for event in log.read(since_seq=2)] == [2, 3]
    assert [event["seq"] for event in log.read(since_seq=2, limit=1)] == [3]
    assert [event["seq"] for event in log.read(newest_first=True, limit=2)] == [3, 2]
    assert len(log.read(event_type_prefix="safety.decision")) == 3
    assert log.read(event_type_prefix="safety.approval") == []
    verify = log.verify()
    assert verify["ok"] is True and verify["chain_ok"] is True
    assert verify["events"] == 3 and verify["anchor_ok"] is True
    assert verify["last_hash"] == events[-1]["hash"]
    stats = log.stats()
    assert stats["events"] == 3 and stats["by_event_type"]["safety.decision"] == 3
    assert log.count() == 3
    assert log.tail(1)[0]["seq"] == 3


def test_audit_detects_tampering_truncation_and_corruption(tmp_path):
    ws = _ws(tmp_path)
    log = AuditLog(ws)
    for i in range(3):
        log.append("safety.decision", actor="main", payload={"effect": "allow", "i": i})
    path = log.path
    lines = path.read_text(encoding="utf-8").splitlines()
    # 1. Tamper a middle record.
    tampered = json.loads(lines[1])
    tampered["payload"]["effect"] = "allow-but-forged"
    patched = [lines[0], json.dumps(tampered), lines[2]]
    path.write_text("\n".join(patched) + "\n", encoding="utf-8")
    verify = log.verify()
    assert verify["ok"] is False and verify["chain_ok"] is False
    assert any("hash mismatch" in err for err in verify["errors"])
    # 2. Restore, then truncate the tail: anchor detects the rollback.
    path.write_text("\n".join(lines[:2]) + "\n", encoding="utf-8")
    truncated = log.verify()
    assert truncated["ok"] is False
    assert any("anchor" in err for err in truncated["errors"])
    assert truncated["events"] == 2
    # 3. Restore, then corrupt a line.
    path.write_text("\n".join(lines[:2]) + "\nnot-json\n", encoding="utf-8")
    corrupt = log.verify()
    assert corrupt["ok"] is False
    assert any("unreadable audit line" in err for err in corrupt["errors"])
    # 4. Appending after tamper must still produce a verifiable event chain
    #    (the old bad line is still reported by verify, never hidden).
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log.append("safety.decision", actor="main", payload={"effect": "deny"})
    assert log.count() == 4


def test_audit_redacts_secrets_and_private_paths(tmp_path):
    ws = _ws(tmp_path)
    log = AuditLog(ws)
    record = log.append("safety.output_flagged", actor="main", payload={
        "api_key": "sk-abcdefghijklmnopqrstuvwx",
        "note": "contact alice@example.com at /home/alice/private.txt",
        "nested": {"password": "hunter2"},
        "workspace_file": str(ws / "notes/a.md"),
    })
    stored = json.dumps(log.read())
    assert "sk-abcdefghijklmnopqrstuvwx" not in stored
    assert "hunter2" not in stored
    assert "alice@example.com" not in stored
    assert "/home/alice" not in stored
    assert "<home>" in stored
    assert record["payload"]["api_key"] == "***"
    assert log.verify()["ok"] is True


def test_audit_anchor_can_be_external(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    anchors = tmp_path / "anchors"
    monkeypatch.setenv("PARTNER_SAFETY_ANCHOR_DIR", str(anchors))
    log = AuditLog(ws)
    log.append("safety.kill_switch_engaged", actor="web", payload={"reason": "test"})
    verify = log.verify()
    assert verify["ok"] is True
    assert verify["anchor_outside_workspace"] is True
    assert str(anchors) in str(verify["anchor_path"])
    # Rewriting the whole in-workspace chain cannot fool an external anchor:
    # append a valid-looking second chain locally and drop the new anchor.
    old_anchor = log.anchor_path.read_text(encoding="utf-8")
    log.append("safety.kill_switch_released", actor="web", payload={"reason": "ok"})
    log.anchor_path.write_text(old_anchor, encoding="utf-8")
    assert log.verify()["ok"] is False


# ---------------------------------------------------------------------------
# Budgets
# ---------------------------------------------------------------------------


BUDGET_CONFIG = {
    "budget": {
        "enabled": True,
        "max_tool_calls_per_job": 10,
        "max_tool_calls_per_agent": 2,
        "max_tool_calls_per_tree": 5,
        "max_turns_per_job": 3,
        "max_tokens_per_job": 1000,
        "max_tokens_per_tree": 1500,
        "max_cost_usd_per_job": 0.02,
        "max_cost_usd_per_tree": 0.05,
        "max_children_per_agent": 2,
        "max_children_per_tree": 3,
        "max_depth": 2,
        "approval_threshold_ratio": 0.9,
        "cost_per_1k_tokens_usd": 0.01,
    },
}


def test_budget_tool_calls_allow_ask_deny_and_approval(tmp_path):
    ws = _ws(tmp_path)
    manager = BudgetManager(ws, config=BUDGET_CONFIG)
    scopes = {"job_id": "job_1", "tree_id": "main", "principal_id": "agent_a", "source": "test"}
    d1 = manager.charge("tool_call", 1, **scopes)
    assert d1.allowed and d1.rule == "budget_allowed" and d1.metadata["recorded"] is True
    assert d1.limit == 2.0  # tightest cap is the per-agent limit
    d2 = manager.charge("tool_call", 1, **scopes)
    assert d2.effect == "ask" and d2.requires_approval
    assert d2.rule.startswith("budget_approval_required:tool_call:agent:agent_a")
    # An ask is not recorded until approved; hard cap still applies.
    assert d1.metadata["event_id"] in json.dumps(manager._load_events()[0])
    assert len(manager._load_events()[0]) == 1
    d2b = manager.charge("tool_call", 1, approval_granted=True, **scopes)
    assert d2b.allowed and d2b.rule == "budget_approved" and d2b.metadata["recorded"] is True
    assert len(manager._load_events()[0]) == 2
    d3 = manager.charge("tool_call", 1, approval_granted=True, **scopes)
    assert d3.denied and d3.rule.startswith("budget_exceeded:tool_call:agent:agent_a")
    assert d3.remaining == 0.0
    assert len(manager._load_events()[0]) == 2  # denied call not recorded
    # Tree cap aggregates across agents/jobs.
    manager.record("tool_call", 3, job_id="job_2", tree_id="main", principal_id="agent_b",
                   source="seed")
    tree_deny = manager.check("tool_call", 1, job_id="job_3", tree_id="main",
                              principal_id="agent_c")
    assert tree_deny.denied and tree_deny.rule.startswith("budget_exceeded:tool_call:tree:main")


def test_budget_token_and_cost_limits(tmp_path):
    ws = _ws(tmp_path)
    service = SafetyService(ws, config=BUDGET_CONFIG)
    scopes = {"job_id": "job_1", "tree_id": "main", "principal_id": "main"}
    ok = service.charge_tokens({"total_tokens": 600}, **scopes)
    assert ok["ok"] is True and ok["tokens"] == 600
    assert abs(ok["cost_usd"] - 0.006) < 1e-9
    # 600 + 500 = 1100 > 1000 token cap -> denied and NOT recorded.
    denied = service.charge_tokens({"prompt_tokens": 200, "completion_tokens": 300}, **scopes)
    assert denied["ok"] is False and denied["effect"] == "deny"
    assert "tokens" in denied["rule"]
    snap = service.budget_status(job_id="job_1", tree_id="main", principal_id="main")
    assert snap["usage"]["tokens"]["job"] == 600.0
    assert snap["usage"]["cost_usd"]["job"] == 0.006
    assert snap["remaining"]["tokens"]["job:job_1"] == 400.0
    # Cost cap: 0.02 USD at 0.01/1k => 2000 tokens; token cap is tighter here,
    # so test the cost cap directly on the manager.
    manager = BudgetManager(ws, config={"budget": {
        "max_tokens_per_job": 100000, "max_tokens_per_tree": 100000,
        "max_cost_usd_per_job": 0.005, "max_cost_usd_per_tree": 100,
        "approval_threshold_ratio": 1.0, "cost_per_1k_tokens_usd": 0.01,
        "max_tool_calls_per_job": 10, "max_tool_calls_per_agent": 10,
        "max_tool_calls_per_tree": 10, "max_turns_per_job": 10,
        "max_children_per_agent": 2, "max_children_per_tree": 3, "max_depth": 2,
    }})
    cost_deny = manager.check("cost_usd", 0.01, job_id="job_c", tree_id="tree_c")
    assert cost_deny.denied and cost_deny.rule.startswith("budget_exceeded:cost_usd")


def test_budget_scope_validation_idempotency_and_corrupt_ledger(tmp_path):
    ws = _ws(tmp_path)
    manager = BudgetManager(ws, config=BUDGET_CONFIG)
    assert manager.check("tool_call", 1).denied  # no scope -> fail closed
    assert manager.check("tool_call", 1, job_id="j").allowed
    assert manager.check("tokens", 10).denied
    assert manager.check("subagent", 1, tree_id="t").denied
    unknown = manager.check("teleport", 1, job_id="j")
    assert unknown.denied and unknown.rule == "budget_unknown_kind"
    negative = manager.check("tool_call", -1, job_id="j")
    assert negative.denied and negative.rule == "budget_invalid_amount"
    assert manager.check("tool_call", "abc", job_id="j").denied
    # Idempotent recording by event_id.
    first = manager.record("tool_call", 1, job_id="job_i", tree_id="tree_i",
                           principal_id="main", event_id="evt_1")
    second = manager.record("tool_call", 1, job_id="job_i", tree_id="tree_i",
                            principal_id="main", event_id="evt_1")
    assert second.get("_deduplicated") is True
    assert manager.usage(kind="tool_call", job_id="job_i")["tool_call"] == 1.0
    assert first["id"] == "evt_1"
    # Corrupt usage ledger -> fail closed.
    with manager.path.open("a", encoding="utf-8") as handle:
        handle.write("{broken line\n")
    corrupt = manager.check("tool_call", 1, job_id="job_i", tree_id="tree_i",
                            principal_id="main")
    assert corrupt.denied and corrupt.rule == "budget_ledger_corrupt"
    snap = manager.snapshot(job_id="job_i", tree_id="tree_i", principal_id="main")
    assert snap["ledger_corrupt_lines"] == 1


def test_budget_turns_subagents_and_snapshot(tmp_path):
    ws = _ws(tmp_path)
    config = {"budget": {**BUDGET_CONFIG["budget"], "max_children_per_agent": 1,
                         "max_depth": 1, "max_turns_per_job": 2,
                         "approval_threshold_ratio": 1.0}}
    service = SafetyService(ws, config=config)
    main = service.main_principal()
    # Turns.
    assert service.charge("turn", 1, job_id="job_t", tree_id="main", principal_id="main").allowed
    assert service.charge("turn", 1, job_id="job_t", tree_id="main", principal_id="main").allowed
    turn3 = service.charge("turn", 1, job_id="job_t", tree_id="main", principal_id="main",
                           approval_granted=True)
    assert turn3.denied and "turn" in turn3.rule
    # Subagent width: second spawn exceeds max_children_per_agent=1.
    child = service.spawn_child(main, "worker-1")
    with pytest.raises(PolicyError):
        service.spawn_child(main, "worker-2")
    snap = service.budget_status(job_id="job_t", tree_id="main", principal_id="main")
    assert snap["usage"]["subagent"]["agent"] == 1.0
    assert snap["usage"]["subagent"]["tree"] == 1.0
    assert snap["limits"]["max_children_per_agent"] == 1
    assert snap["events"] >= 3
    assert child.id == "worker-1"


# ---------------------------------------------------------------------------
# Kill switch / cancel tokens
# ---------------------------------------------------------------------------


def test_kill_switch_engage_release_and_fail_closed_corruption(tmp_path):
    ws = _ws(tmp_path)
    audit = AuditLog(ws)
    ks = KillSwitch(ws, audit=audit)
    assert ks.is_engaged() is False
    status = ks.engage(reason="stop everything", by="tester")
    assert status["engaged"] is True and status["reason"] == "stop everything"
    assert ks.is_engaged() is True
    assert ks.check()["stopped"] is True and ks.check()["source"] == "kill_switch"
    events = audit.read(event_type_prefix="safety.kill_switch")
    assert events[-1]["event_type"] == "safety.kill_switch_engaged"
    released = ks.release(by="tester", reason="resume")
    assert released["engaged"] is False
    assert ks.check()["stopped"] is False
    assert audit.read(event_type_prefix="safety.kill_switch")[-1]["event_type"] == "safety.kill_switch_released"
    # Corrupt state file -> fail closed (treated as engaged).
    ks.path.write_text("{broken", encoding="utf-8")
    corrupt = ks.status()
    assert corrupt["engaged"] is True and corrupt["corrupt"] is True
    assert ks.is_engaged() is True
    assert ks.check()["stopped"] is True


def test_cancel_tokens_are_scoped(tmp_path):
    ws = _ws(tmp_path)
    audit = AuditLog(ws)
    ks = KillSwitch(ws, audit=audit)
    assert ks.check("job_1")["stopped"] is False
    ks.request_cancel("job_1", reason="user cancelled", by="web")
    cancelled = ks.check("job_1")
    assert cancelled["stopped"] is True and cancelled["source"] == "cancel_token"
    assert cancelled["reason"] == "user cancelled"
    assert ks.check("job_2")["stopped"] is False
    assert ks.is_cancelled("job_1") is True and ks.is_cancelled("job_2") is False
    assert audit.read(event_type_prefix="safety.cancel_requested")
    cleared = ks.clear_cancel("job_1", by="web")
    assert cleared["removed"] is True
    assert ks.check("job_1")["stopped"] is False
    assert audit.read(event_type_prefix="safety.cancel_cleared")
    # Corrupt cancel file -> fail closed.
    ks.cancel_path.write_text("not-json", encoding="utf-8")
    corrupt = ks.check("job_1")
    assert corrupt["stopped"] is True and corrupt["source"] == "cancel_token"


def test_service_kill_switch_blocks_authorize_hooks_and_spawn(tmp_path):
    ws = _ws(tmp_path)
    service = SafetyService(ws)
    main = service.main_principal()
    assert service.authorize(main, "fs.read", "notes/a.md").allowed
    state = service.engage_kill_switch("incident", by="web")
    assert state["engaged"] is True
    assert service.is_killed() is True
    denied = service.authorize(main, "fs.read", "notes/a.md")
    assert denied.denied and denied.rule == "kill_switch"
    assert "stopped by kill_switch" in denied.reason
    # Kill-switch denials are audited.
    events = service.audit.read(event_type_prefix="safety.decision")
    assert events[-1]["payload"]["rule"] == "kill_switch"
    # Budget checks refuse while engaged.
    budget_deny = service.charge("tool_call", 1, job_id="job_1", tree_id="main", principal_id="main")
    assert budget_deny.denied and budget_deny.rule == "kill_switch"
    # Spawning a child is refused.
    with pytest.raises(PolicyError, match="kill"):
        service.spawn_child(main, "worker")
    # Explain reflects the kill switch.
    explained = service.explain(main, "fs.read", "notes/a.md")
    assert explained["decision"]["rule"] == "kill_switch"
    # Pipeline pre-hook denies while engaged.
    import asyncio

    from partner.tools import ToolCall, ToolDescriptor, ToolPipeline, ToolRegistry, ToolResult

    class ReadTool:
        descriptor = ToolDescriptor(
            name="fs_read",
            description="Read a workspace file for the test.",
            inputs={"type": "object", "properties": {"path": {"type": "string"}},
                    "required": ["path"], "additionalProperties": False},
            timeout_seconds=10,
            side_effects="read",
        )

        async def execute(self, call, ctx):
            return ToolResult(call_id=call.call_id, name=call.name, ok=True,
                              content=[{"type": "text", "text": "hello"}])

    registry = ToolRegistry()
    registry.register(ReadTool())
    hooks = service.hooks(main, job_id="job_k", tree_id="main")
    pipeline = ToolPipeline(registry, hooks=hooks)
    blocked = asyncio.run(pipeline.call(ToolCall("c1", "fs_read", {"path": "notes/a.md"})))
    assert blocked.ok is False and "kill_switch" in (blocked.error or "")
    assert "stopped" in (blocked.error or "")
    # Release restores operation (and audit records the release).
    service.release_kill_switch(by="web", reason="resolved")
    allowed = asyncio.run(pipeline.call(ToolCall("c2", "fs_read", {"path": "notes/a.md"})))
    assert allowed.ok is True
    assert service.audit.read(event_type_prefix="safety.kill_switch")[-1]["event_type"] == "safety.kill_switch_released"


def test_budget_guard_can_cancel_a_job_mid_run(tmp_path):
    ws = _ws(tmp_path)
    service = SafetyService(ws)
    main = service.main_principal()
    service.request_cancel("job_c", reason="cancel requested", by="web")
    import asyncio

    from partner.tools import ToolCall, ToolDescriptor, ToolPipeline, ToolRegistry, ToolResult

    class ReadTool:
        descriptor = ToolDescriptor(
            name="fs_read",
            description="Read a workspace file for the test.",
            inputs={"type": "object", "properties": {"path": {"type": "string"}},
                    "required": ["path"], "additionalProperties": False},
            timeout_seconds=10,
            side_effects="read",
        )

        async def execute(self, call, ctx):
            return ToolResult(call_id=call.call_id, name=call.name, ok=True,
                              content=[{"type": "text", "text": "hello"}])

    registry = ToolRegistry()
    registry.register(ReadTool())
    pipeline = ToolPipeline(registry, hooks=service.hooks(main, job_id="job_c", tree_id="main"))
    result = asyncio.run(pipeline.call(ToolCall("c1", "fs_read", {"path": "notes/a.md"})))
    assert result.ok is False and "cancel_token" in (result.error or "")
    assert service.audit.read(event_type_prefix="safety.cancel_requested")
