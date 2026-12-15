"""Entry decision: one model call per turn decides answer vs bounded work."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from partner.kernel.jobs import JobRecord
from partner.routing import classify_request
from partner.runtime.entry_decision import (
    DECISION_PROMPT,
    build_prompt,
    decide_turn,
    parse_decision,
)


def _job(**overrides) -> JobRecord:
    data = {
        "job_id": "job_entry_decision",
        "status": "queued",
        "request": "你好，介绍一下你自己",
        "flow_id": "flow_test",
        "flow_type": "project_iteration",
        "channel": "web",
        "intent_contract": {"entry": "turn", "entry_provider": "adream"},
        "created_at": "2026-12-09T00:00:00+00:00",
        "updated_at": "2026-12-09T00:00:00+00:00",
    }
    data.update(overrides)
    return JobRecord(**data)


def test_prompt_includes_history_and_message():
    prompt = build_prompt("现在的状态怎么样？", [
        {"role": "user", "text": "你好"},
        {"role": "assistant", "text": "你好，我是 Partner 研究助手。"},
    ])
    assert DECISION_PROMPT[:20] in prompt
    assert "用户：你好" in prompt
    assert "助手：你好，我是 Partner 研究助手。" in prompt
    assert "现在的状态怎么样？" in prompt


def test_parse_direct_answer_json():
    parsed = parse_decision(json.dumps({"mode": "direct_answer", "reply": "我是助手。"},
                                       ensure_ascii=False))
    assert parsed["mode"] == "direct_answer"
    assert parsed["reply"] == "我是助手。"
    assert parsed["plan"] == []
    assert parsed["profile"] == "quick"


def test_parse_work_plan_from_fenced_json():
    raw = "```json\n" + json.dumps(
        {"mode": "project_iteration", "plan": ["检查目录", "汇总结果"]},
        ensure_ascii=False) + "\n```"
    parsed = parse_decision(raw)
    assert parsed["mode"] == "project_iteration"
    assert parsed["plan"] == ["检查目录", "汇总结果"]


def test_parse_garbage_falls_back_to_direct_answer():
    parsed = parse_decision("这是一段不是 JSON 的普通回答。")
    assert parsed["mode"] == "direct_answer"
    assert parsed["reply"] == "这是一段不是 JSON 的普通回答。"


def test_decide_turn_uses_injected_model_once():
    calls: list[tuple] = []

    def fake_chat(workspace, provider, prompt):
        calls.append((workspace, provider, prompt))
        return json.dumps({"mode": "direct_answer", "reply": "收到。"}, ensure_ascii=False)

    decision = decide_turn(workspace=Path("/tmp/ws"), text="在吗",
                           messages=[{"role": "user", "text": "在吗"}],
                           provider="adream", chat=fake_chat)
    assert decision["mode"] == "direct_answer"
    assert decision["reply"] == "收到。"
    assert len(calls) == 1
    assert calls[0][1] == "adream"


def test_decide_turn_work_without_plan_falls_back_to_request():
    def fake_chat(workspace, provider, prompt):
        return json.dumps({"mode": "project_iteration"}, ensure_ascii=False)

    decision = decide_turn(workspace=Path("/tmp/ws"), text="检查服务健康",
                           chat=fake_chat)
    assert decision["mode"] == "project_iteration"
    assert decision["plan"]
    assert any("检查服务健康" in step for step in decision["plan"])


def test_decide_turn_survives_model_failure():
    def broken(workspace, provider, prompt):
        raise RuntimeError("gateway down")

    decision = decide_turn(workspace=Path("/tmp/ws"), text="你好", chat=broken)
    assert decision["mode"] == "direct_answer"
    assert "暂时不可用" in decision["reply"]
    assert "gateway down" in decision["error"]


def _walk(worker, job):
    from partner.runtime.event_worker import EventWorker

    saved: list[JobRecord] = []
    traces: list[JobRecord] = []
    worker._save_job = lambda record: saved.append(record)
    worker._write_terminal_trace = lambda record: traces.append(record)
    result = EventWorker._apply_entry_decision(worker, job)
    return result, saved, traces


def test_entry_decision_switches_to_real_direct_answer_flow(tmp_path, monkeypatch):
    from partner.event_fabric import EventFlowController, EventFlowStore, build_catalog
    from partner.event_flows.registry import build_flow_registry
    from partner.runtime import entry_decision
    from partner.runtime.event_worker import EventWorker

    store = EventFlowStore(tmp_path)
    flows = build_flow_registry(str(tmp_path))
    catalog = build_catalog(workspace=str(tmp_path))
    old = EventFlowController(store).start(
        flows.get("project_iteration"), catalog_version=catalog.version,
        builtin_catalog_version=catalog.builtin_version, task_id="job_direct_flow",
        project_id="p", instance_id="01")
    old.root_event_id = "evt_direct"
    store.save(old)
    job = _job(job_id="job_direct_flow", flow_id=old.flow_id, flow_type="project_iteration")
    saved: list[JobRecord] = []
    worker = SimpleNamespace(root=tmp_path, instance_id="01", store=store, flows=flows,
                            _save_job=saved.append, _write_terminal_trace=lambda record: None)
    monkeypatch.setattr(entry_decision, "decide_turn", lambda **kwargs: {
        "mode": "direct_answer", "reply": "直接回答", "plan": []})
    result = EventWorker._apply_entry_decision(worker, job)
    # U1/U2: direct answer is a real flow; entry decision never completes the job.
    assert result is False
    assert job.status == "queued"
    assert job.flow_type == "direct_answer"
    assert job.flow_id != old.flow_id
    assert job.intent_contract["entry_reply"] == "直接回答"
    assert job.intent_contract["entry_flow"] == "direct_answer"
    assert "turn_reply" not in (job.metadata or {})
    new_state = store.load(job.flow_id)
    assert new_state.flow_type == "direct_answer"
    assert [n.node_id for n in flows.get("direct_answer").nodes] == [
        "compose", "send", "delivery_verify"]
    assert store.load(old.flow_id).status == "cancelled"
    assert saved


def test_entry_decision_keeps_plan_for_the_flow(monkeypatch):
    from partner.runtime import entry_decision

    monkeypatch.setattr(entry_decision, "decide_turn", lambda **kwargs: {
        "mode": "project_iteration", "reply": "", "plan": ["第一步", "第二步"]})
    worker = SimpleNamespace(root=Path("/tmp/ws"), instance_id="shared-0")
    job = _job(request="整理一份简报")
    result, saved, _ = _walk(worker, job)
    assert result is False
    assert job.status == "queued"
    assert "entry" not in job.intent_contract
    assert job.intent_contract["precomputed_plan"] == ["第一步", "第二步"]
    assert saved


def test_non_turn_job_is_untouched():
    worker = SimpleNamespace(root=Path("/tmp/ws"), instance_id="shared-0")
    job = _job(intent_contract={"route": "project_iteration"})
    result, saved, traces = _walk(worker, job)
    assert result is False
    assert saved == [] and traces == []
    assert job.status == "queued"


def test_parse_flow_recommendation():
    parsed = parse_decision(json.dumps({
        "mode": "project_iteration", "profile": "deep",
        "flow": "research_brief", "plan": ["读 papers/", "写报告"]}, ensure_ascii=False))
    assert parsed["flow"] == "research_brief"
    assert parse_decision(json.dumps({"mode": "project_iteration",
                                      "flow": "not_a_flow"}))["flow"] == ""


def test_normalize_entry_flow_guards_quality_and_evidence(tmp_path):
    from partner.runtime.entry_decision import normalize_entry_flow

    rule = classify_request("调研 2026 RSI 论文")
    decision = {"mode": "project_iteration"}
    assert normalize_entry_flow("quick_action", decision, rule, "调研 2026 RSI 论文",
                                tmp_path) == "project_iteration"
    assert normalize_entry_flow("research_brief", decision, rule, "调研 2026 RSI 论文",
                                tmp_path) == "project_iteration"
    (tmp_path / "papers").mkdir()
    (tmp_path / "papers" / "p1.md").write_text("# Paper A", encoding="utf-8")
    local_rule = classify_request("阅读 papers/ 下的论文并比较")
    assert normalize_entry_flow("research_brief", decision, local_rule,
                                "阅读 papers/ 下的论文并比较", tmp_path) == "research_brief"
    quick_rule = classify_request("读取 data/ 目录并写 submission.json")
    assert normalize_entry_flow("quick_action", decision, quick_rule,
                                "读取 data/ 目录并写 submission.json", tmp_path) == "quick_action"
    assert normalize_entry_flow("bogus", decision, quick_rule, "读取 data/", tmp_path) == ""


def test_decide_turn_attaches_flow(tmp_path):
    (tmp_path / "papers").mkdir()
    (tmp_path / "papers" / "p1.md").write_text("# Paper A", encoding="utf-8")

    def fake_chat(workspace, provider, prompt):
        return json.dumps({"mode": "project_iteration", "profile": "deep",
                           "flow": "research_brief", "plan": ["读 papers/", "写结论"]},
                          ensure_ascii=False)

    decision = decide_turn(workspace=tmp_path, text="阅读 papers/ 下的论文并比较",
                           chat=fake_chat)
    assert decision["mode"] == "project_iteration"
    assert decision["flow"] == "research_brief"


def test_worker_switches_precreated_flow(tmp_path):
    from partner.event_fabric import EventFlowController, EventFlowStore, build_catalog
    from partner.event_flows.registry import build_flow_registry
    from partner.runtime.event_worker import EventWorker

    store = EventFlowStore(tmp_path)
    flows = build_flow_registry(str(tmp_path))
    catalog = build_catalog(workspace=str(tmp_path))
    old = EventFlowController(store).start(
        flows.get("project_iteration"), catalog_version=catalog.version,
        builtin_catalog_version=catalog.builtin_version, task_id="job_flow_switch",
        project_id="p", instance_id="01")
    old.root_event_id = "evt_switch"
    store.save(old)
    job = _job(flow_id=old.flow_id, flow_type="project_iteration")
    worker = SimpleNamespace(root=Path(tmp_path), store=store, flows=flows,
                             instance_id="01")
    changed = EventWorker._apply_entry_flow_switch(worker, job, {"flow": "research_brief"})
    assert changed is True
    assert job.flow_type == "research_brief"
    assert job.flow_id != old.flow_id
    new_state = store.load(job.flow_id)
    assert new_state.flow_type == "research_brief"
    assert new_state.root_event_id == "evt_switch"
    assert store.load(old.flow_id).status == "cancelled"
