"""U1/U2: unified entry flows, direct_answer as a real flow, rules injection."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from partner.event_fabric import EventFlowController, EventFlowStore, build_catalog
from partner.event_flows.registry import build_flow_registry
from partner.events import entry as entry_events
from partner.kernel.jobs import JobRecord
from partner.runtime import entry_decision
from partner.runtime.event_worker import EventWorker
from partner.web import turn


def test_direct_and_computer_use_flow_definitions_are_real(tmp_path):
    flows = build_flow_registry(str(tmp_path))
    direct = flows.get("direct_answer")
    assert direct.version == "1.4.0"
    assert [n.node_id for n in direct.nodes] == ["compose", "send", "delivery_verify"]
    assert [n.event_type for n in direct.nodes] == [
        "interaction.entry_reply", "delivery.send_text", "delivery.verify"]
    assert all(n.event_type not in {"interaction.direct_answer", "presentation.message_compose",
                                   "presentation.message_critic"} for n in direct.nodes)
    cua = flows.get("computer_use")
    assert [n.node_id for n in cua.nodes] == [
        "understand", "plan", "computer_use", "verify", "compose", "send", "delivery_verify"]
    assert cua.nodes[0].event_type == "computer_use.prepare"


def test_entry_reply_reuses_precomputed_reply_with_zero_model_calls():
    out = entry_events.entry_reply(SimpleNamespace(workspace="/tmp", job_id="j"),
                                   {"intent_contract": {"entry_reply": "直接回答"}})
    assert out["answer"] == "直接回答" and out["message"] == "直接回答"
    assert out["model_calls"] == 0
    out2 = entry_events.entry_reply(SimpleNamespace(workspace="/tmp", job_id="j"),
                                    {"run_context": {"entry_reply": "来自运行上下文"}})
    assert out2["answer"] == "来自运行上下文"


def test_direct_bubble_has_no_work_header_or_artifact_section(tmp_path, monkeypatch):
    store = EventFlowStore(tmp_path)
    flows = build_flow_registry(str(tmp_path))
    catalog = build_catalog(workspace=str(tmp_path))
    flow = EventFlowController(store).start(
        flows.get("direct_answer"), catalog_version=catalog.version,
        builtin_catalog_version=catalog.builtin_version, task_id="job_direct_bubble",
        project_id="p", instance_id="01")
    flow.status = "completed"
    flow.node_outputs = {"compose": {"message": "你好，我是 Partner 研究助手。"}}
    store.save(flow)
    job_path = tmp_path / "state/application/jobs/job_direct_bubble.json"
    job_path.parent.mkdir(parents=True, exist_ok=True)
    job_path.write_text(json.dumps({
        "job_id": "job_direct_bubble", "status": "completed",
        "request": "你好", "flow_id": flow.flow_id,
        "flow_type": "direct_answer", "route": "direct_answer",
        "metadata": {}, "intent_contract": {"entry_flow": "direct_answer"},
    }), encoding="utf-8")
    monkeypatch.setattr(turn, "_record", lambda ws, jid: json.loads(job_path.read_text()))
    monkeypatch.setattr(turn, "_event_rows", lambda ws, jid: [])
    result = turn.work_result(tmp_path, "job_direct_bubble")
    assert result["kind"] == "direct_answer"
    assert result["reply"] == "你好，我是 Partner 研究助手。"
    text = turn.compose_work_text(result)
    assert text == "你好，我是 Partner 研究助手。"
    assert "工作已完成" not in text and "产物：" not in text and "本次运行没有登记产物" not in text


def test_direct_answer_can_switch_without_any_model_call_at_flow(tmp_path, monkeypatch):
    from partner.runtime import entry_decision as ed

    store = EventFlowStore(tmp_path)
    flows = build_flow_registry(str(tmp_path))
    catalog = build_catalog(workspace=str(tmp_path))
    old = EventFlowController(store).start(
        flows.get("project_iteration"), catalog_version=catalog.version,
        builtin_catalog_version=catalog.builtin_version, task_id="job_rules",
        project_id="p", instance_id="01")
    store.save(old)
    job = JobRecord(job_id="job_rules", status="queued", request="在吗",
                    flow_id=old.flow_id, flow_type="project_iteration", channel="web",
                    intent_contract={"entry": "turn", "entry_provider": "adream"},
                    created_at="2026-12-15T00:00:00+00:00",
                    updated_at="2026-12-15T00:00:00+00:00")
    saved: list[JobRecord] = []
    worker = SimpleNamespace(root=tmp_path, instance_id="01", store=store, flows=flows,
                             _save_job=saved.append, _write_terminal_trace=lambda r: None)
    monkeypatch.setattr(ed, "decide_turn", lambda **kw: {
        "mode": "direct_answer", "reply": "在的。", "plan": [], "flow": "direct_answer"})
    assert EventWorker._apply_entry_decision(worker, job) is False
    assert job.flow_type == "direct_answer" and job.intent_contract["entry_reply"] == "在的。"


def test_cua_is_deterministic_without_entry_model(tmp_path):
    calls: list = []

    def fake_chat(*args, **kwargs):
        calls.append(args)
        return "{}"

    decision = entry_decision.decide_turn(
        workspace=tmp_path, text="帮我截取一下桌面截图", chat=fake_chat)
    assert decision["mode"] == "project_iteration"
    assert decision["flow"] == "computer_use"
    assert decision["deterministic"] is True
    assert calls == []


def test_build_prompt_injects_approved_protocol_rules(tmp_path, monkeypatch):
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "reply.md").write_text(
        "---\nid: reply-shape\ntitle: 回复形状\nversion: 1\nstatus: approved\n"
        "approved_by: user-owner\n---\n先给结论，再给证据。\n", encoding="utf-8")
    (rules / "protocol.json").write_text(json.dumps({
        "protocol_version": 3, "approved_rules": ["reply-shape"]}), encoding="utf-8")
    prompt = entry_decision.build_prompt("你好", [], workspace=tmp_path)
    assert "用户已批准交互协议 v3" in prompt
    assert "先给结论，再给证据。" in prompt
    # An isolated workspace with no rules injects nothing (repo rules may be
    # user-approved and must not leak into unrelated workspaces).
    isolated = tmp_path / "isolated"
    isolated.mkdir()
    plain = entry_decision.build_prompt("你好", [], workspace=isolated)
    assert "用户已批准交互协议" not in plain


def test_start_work_records_protocol_version_and_routes(monkeypatch):
    captured: dict = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(job_id="job_proto")

    monkeypatch.setattr("partner.application.orchestrator.orchestrate_submit", fake_submit)
    import partner.protocol.rules as rules_mod

    monkeypatch.setattr(rules_mod, "protocol_version", lambda *a, **k: 7)
    monkeypatch.setattr(rules_mod, "rules_dir", lambda *a, **k: Path("/tmp/rules"))
    import partner.web.chat as chat_store

    monkeypatch.setattr(chat_store, "update_message", lambda **kw: None)
    monkeypatch.setattr(turn, "_start_monitor", lambda *a, **k: None)
    monkeypatch.setattr(turn, "_recent_messages", lambda *a, **k: [])
    import partner.routing as routing

    monkeypatch.setattr(routing, "classify_request", lambda *a, **k: SimpleNamespace(
        mode="direct_answer", profile="quick", research_intent=False, reason="test"))
    monkeypatch.setattr(routing, "local_evidence_research", lambda *a, **k: False)
    monkeypatch.setattr(turn, "_append_work_step", lambda *a, **k: None)
    job_id = turn.start_work(Path("/tmp/ws"), "conv_x", "msg_x", "你好")
    assert job_id == "job_proto"
    contract = captured["intent_contract"]
    assert contract["protocol_version"] == 7
    assert contract["entry"] == "turn"
