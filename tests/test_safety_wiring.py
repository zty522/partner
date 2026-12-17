"""Safety base wiring (2026-12-17): subagent read-only policy/kill/output + main output guard."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from partner.subagents.runner import AgentLoopRunner, RunControl
from partner.subagents.models import SubagentTask
from partner.safety.service import get_safety_service, reset_safety_services


class _Provider:
    name = "fake"
    provider = "fake"

    def __init__(self, replies=None):
        self.replies = list(replies or [])
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append(list(messages))
        if self.replies:
            return self.replies.pop(0)
        return SimpleNamespace(
            content="done", tool_calls=[], model="fake", provider="fake",
            usage={"prompt_tokens": 1, "completion_tokens": 1}, elapsed_ms=1,
            finish_reason="stop",
        )


def _task(ws):
    return SubagentTask(
        subagent_id="sub_1", name="parent/child", parent="parent", title="t",
        prompt="read the note", attempt=1, workspace=str(ws), child_session_id="",
    )


def _ws(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "note.md").write_text("hello\n", encoding="utf-8")
    reset_safety_services()
    return tmp_path


def test_subagent_runner_uses_read_only_safety_principal_and_hooks(tmp_path):
    ws = _ws(tmp_path)
    runner = AgentLoopRunner(ws, llm=_Provider())
    safety, principal = runner._safety_principal(_task(ws))
    try:
        assert principal.role == "read_only"
        caps, _approvals = safety.policy.effective(principal)
        assert "fs.read" in caps
        for forbidden in ("fs.write", "shell", "cua", "config", "judge", "ledger", "subagent"):
            assert forbidden not in caps
        # policy independently denies a write for the child principal
        decision = safety.authorize(principal, "fs.write", "notes/out.md")
        assert decision.denied
        from partner.session.log import SessionLog
        session = SessionLog.create(ws, title="child", model="fake")
        pipeline, registered = runner._build_pipeline(
            session, safety=safety, principal=principal, job_id="parent/child")
        assert set(registered) <= {"fs_read", "fs_list", "fs_glob", "fs_search", "fs_stat", "fs_tree"}
        hook_names = [type(h).__name__ for h in pipeline.hooks]
        assert "SafetyPolicyPreHook" in hook_names
        assert "SafetyOutputPostHook" in hook_names
    finally:
        reset_safety_services()


def test_subagent_run_is_stopped_by_kill_switch_before_any_model_step(tmp_path):
    ws = _ws(tmp_path)
    safety = get_safety_service(ws)
    safety.engage_kill_switch(reason="test emergency stop", by="tester")
    provider = _Provider()
    runner = AgentLoopRunner(ws, llm=provider)
    try:
        result = runner.run(_task(ws), RunControl())
        assert result.status == "failed"
        assert "ERR_SUBAGENT_STOPPED" in result.error
        assert provider.calls == []
    finally:
        reset_safety_services()


def test_main_pipelines_include_safety_output_guard(tmp_path):
    from partner.cua import chat_runner
    from partner.session.log import SessionLog
    from partner.web import agent_api

    ws = _ws(tmp_path)
    session = SessionLog.create(ws, title="main", model="fake")
    pipeline = agent_api._pipeline(ws, session)
    hook_names = [type(h).__name__ for h in pipeline.hooks]
    assert "SafetyOutputPostHook" in hook_names
    assert "SafetyPolicyPreHook" not in hook_names  # CUA auto policy reconciliation is a documented gap
    # CUA chat_runner accepts the output guard as injected hooks (events/entry
    # builds them) so the cua package does not import safety (avoids import cycle).
    import inspect
    assert "extra_post_hooks" in inspect.signature(chat_runner.run_cua_turn).parameters
    assert "extra_post_hooks" in inspect.signature(chat_runner.run_agent_turn).parameters
    reset_safety_services()


def _entry_params(mode: str):
    return {
        "intent_contract": {
            "web_session_id": "sess_safety_wire", "entry_provider": "fake",
            "entry_model": "fake", "cua_approval_mode": mode,
        },
        "flow_outputs": {"understand": {
            "enabled": True, "session_id": "cua:msg_wire",
            "auto_allowed_apps": ["excel"],
        }},
        "request": "open excel",
    }


def test_entry_manual_cua_gets_policy_prehooks_and_approval_gate_but_auto_does_not(tmp_path, monkeypatch):
    from partner.cua import chat_runner
    from partner.events import entry
    from partner.safety.service import SafetyApprovalGate, get_safety_service

    ws = _ws(tmp_path)
    calls = []

    def fake_run(**kwargs):
        calls.append(kwargs)
        return {"text": "ok", "status": "done", "session_id": "sess_safety_wire"}

    monkeypatch.setattr(chat_runner, "run_cua_turn", fake_run)
    ctx = SimpleNamespace(workspace=str(ws), job_id="job_wire")
    try:
        manual = entry.cua_run(ctx, _entry_params("manual"))
        assert manual["ok"] is True
        ml = calls[-1]
        assert ml["extra_pre_hooks"], "manual CUA must get SafetyPolicyPreHook"
        assert ml["extra_post_hooks"], "manual CUA must get SafetyOutputPostHook"
        assert callable(ml["approval_wrapper"])
        gate = ml["approval_wrapper"](None)
        assert isinstance(gate, SafetyApprovalGate)
        assert gate.approval_mode == "manual"

        auto = entry.cua_run(ctx, _entry_params("auto"))
        assert auto["ok"] is True
        al = calls[-1]
        assert al["extra_pre_hooks"] == []
        assert al["approval_wrapper"] is None
        assert al["extra_post_hooks"], "auto CUA still gets output guard"
        # policy gate would deny auto CUA open in default policy; auto keeps CUA auto path (documented gap)
        safety = get_safety_service(ws)
        assert safety is not None
    finally:
        reset_safety_services()


def test_entry_cua_kill_switch_fails_closed_before_runner(tmp_path, monkeypatch):
    from partner.cua import chat_runner
    from partner.events import entry
    from partner.safety.service import get_safety_service

    ws = _ws(tmp_path)
    safety = get_safety_service(ws)
    safety.engage_kill_switch(reason="test stop", by="tester")
    calls = []
    monkeypatch.setattr(chat_runner, "run_cua_turn", lambda **kw: calls.append(kw) or {"text": "x", "status": "done"})
    try:
        out = entry.cua_run(SimpleNamespace(workspace=str(ws), job_id="job_kill"), _entry_params("manual"))
        assert calls == []
        assert out["ok"] is False
        assert "kill_switch" in out.get("error", "")
        assert "安全急停" in out.get("answer", "")
    finally:
        reset_safety_services()
