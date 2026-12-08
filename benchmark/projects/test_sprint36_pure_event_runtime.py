from __future__ import annotations

import asyncio
import json
import pytest
from pathlib import Path

from partner.application import ApplicationReadModel, PartnerApplicationService
from partner.event_fabric import EventFlowController, EventFlowStore, EventLedger, EventSummary, build_catalog
from partner.runtime.event_worker import EventWorker


class FakeAgent:
    last_usage = {"total_tokens": 37}

    def chat(self, _prompt, purpose="chat", **_kwargs):
        values = {
            "intent_observe": '{"goal":"形成真实证据","constraints":[],"success_criteria":["文件存在"],"evidence_requirements":["文件"],"route":"project","reason":"明确"}',
            "intent_counter_read": '{"goal":"形成真实证据","constraints":[],"success_criteria":["文件存在"],"evidence_requirements":["文件"],"route":"project","reason":"无授权扩张"}',
            "intent_synthesize": '{"goal":"形成真实证据","constraints":[],"success_criteria":["文件存在"],"evidence_requirements":["文件"],"route":"project","reason":"可证伪"}',
            "project_hypothesis_propose": '{"hypotheses":[{"id":"h1","claim":"动作会留下文件证据","event_type":"project.agent_action"}],"reason":"最小假设"}',
            "project_hypothesis_critic": '{"accepted":["h1"],"rejected":[],"unknowns":[],"reason":"可执行"}',
            "project_action_select": '{"selected_event":"project.agent_action","parameters":{},"reason":"最小动作","success_criteria":["文件"],"evidence_contract":["文件"],"rollback":"删除文件"}',
            "project_outcome_reflect": '{"supported":["h1"],"rejected":[],"unknown":[],"business_delta":true,"next_question":"无","lesson":"证据链有效","evidence_refs":[]}',
            "decision_assess_next": '{"primary_route":"complete","side_routes":[],"reason":"目标完成","resume_event":"","next_event_candidates":[]}',
            "message_compose": '【项目】我执行了最小动作，文件证据已通过核验。这证明本轮目标已经完成；现在等待你的下一条消息。',
            "message_critic": '{"accepted":true,"problems":[],"revised_message":""}',
            "message_factcheck": '{"unsupported_claims":[]}',
        }
        return values.get(purpose, '{"content":"记录","evidence_refs":[],"confidence":0.7}')

    def execute_task(self, _prompt):
        if "sources" in _prompt and "真实联网检索" in _prompt:
            return '{"sources":[{"query":"event runtime","title":"Official source","url":"https://example.org/spec","snippet":"bounded events"}]}'
        return "真实动作已执行，并产生了可核验的本地结果。"

    def search_web(self, _query):
        return []


def workspace(tmp_path: Path) -> Path:
    (tmp_path / "config").mkdir()
    (tmp_path / "config/partner_config.json").write_text('{"agent":{"backend":"direct"}}')
    for instance in ("01", "02", "03", "04", "05"):
        (tmp_path / "instances" / instance).mkdir(parents=True)
    return tmp_path


def test_application_dispatches_flow_not_legacy_inbox(tmp_path):
    root = workspace(tmp_path)
    result = PartnerApplicationService(root).submit(
        "推进04项目并形成一个真实证据", channel="local", sender_id="test", persona_hint="04")
    assert result.accepted
    job = PartnerApplicationService(root).list_jobs(limit=1)[0]
    assert job["status"] == "dispatched"
    assert job["message_id"].startswith("flow:")
    assert not (root / "instances/04/state/desktop_inbox.jsonl").exists()


def test_project_flow_reaches_terminal_with_evidence(tmp_path):
    root = workspace(tmp_path); service = PartnerApplicationService(root)
    result = service.submit("推进04项目并形成一个真实证据", channel="local",
                            sender_id="test", persona_hint="04")
    worker = EventWorker(root, "04"); worker.adapter = FakeAgent()
    # project_iteration flow 现有 34 个节点，循环上限需覆盖全部节点+终态（30 不够）。
    for _ in range(40):
        job = worker.next_job()
        if not job: break
        asyncio.run(worker.run_job_checkpoint(job))
        if service.list_jobs(limit=1)[0]["status"] in {"completed", "failed"}: break
    job = service.list_jobs(limit=1)[0]
    assert job["status"] == "completed", job
    assert "execute" in job["completed_event_ids"]
    assert "delivery_verify" in job["completed_event_ids"]
    assert EventLedger(root).verify()["ok"]
    assert ApplicationReadModel(str(root)).updates(limit=20)


def test_catalog_has_no_legacy_events(tmp_path):
    catalog = build_catalog(workspace=tmp_path)
    assert not [name for name in catalog.names() if name.startswith("legacy.")]
    try:
        build_catalog(workspace=tmp_path, include_legacy=True)
    except ValueError as exc:
        assert "retired" in str(exc)
    else:
        raise AssertionError("legacy catalog unexpectedly enabled")


def test_interrupted_non_idempotent_event_is_not_replayed(tmp_path, monkeypatch):
    from partner.events import interaction
    def intent(_ctx, _params):
        return {"ok": True, "status": "completed", "model_calls": 0,
                "semantic_output": {"route": "project_iteration",
                                    "dispatch_target": "literature_github_learning",
                                    "goal": "推进项目", "warm_reply": "开始推进"}}
    monkeypatch.setattr(interaction, "intent_observe", intent)
    monkeypatch.setattr(interaction, "intent_counter_read", intent)
    monkeypatch.setattr(interaction, "intent_synthesize", intent)
    root = workspace(tmp_path); service = PartnerApplicationService(root)
    service.submit("推进04项目", channel="local", sender_id="test", persona_hint="04")
    worker = EventWorker(root, "04"); job = worker.next_job(); state = worker.store.load(job.flow_id)
    definition = worker.flows.get(state.flow_type)
    state.ready_node_ids = ["execute"]; state.current_event_id = "evt_interrupted"
    event = worker.ledger.create("project.action_execute", "project", event_id="evt_interrupted",
                                 job_id=job.job_id, flow_id=state.flow_id, node_id="execute")
    worker.ledger.transition(event, "running"); worker.store.save(state)
    asyncio.run(worker.run_job_checkpoint(job))
    recovered = worker.store.load(state.flow_id)
    assert "execute" in recovered.failed_node_ids
    summary = next(x for x in worker.ledger.recent_summaries(limit=20, include_audit=True)
                   if x["event_id"] == "evt_interrupted")
    assert summary["mechanism"] == "recovery/non_idempotent_unknown"


def test_job_controls_are_checkpoint_safe_and_shared_by_channels(tmp_path):
    root = workspace(tmp_path); service = PartnerApplicationService(root)
    submitted = service.submit("推进04代码学习项目", channel="gui", sender_id="test", persona_hint="04")
    paused = service.control_job(submitted.job_id, "pause")
    assert paused["ok"] and paused["status"] == "paused"
    assert EventWorker(root, "04").next_job() is None
    resumed = service.control_job(submitted.job_id, "resume")
    assert resumed["ok"] and resumed["status"] == "running"
    assert EventWorker(root, "04").next_job().job_id == submitted.job_id
    cancelled = service.control_job(submitted.job_id, "cancel")
    assert cancelled["ok"] and cancelled["status"] == "cancelled"


def test_supported_frontends_use_shared_application_contract():
    pytest.skip("desktop_gui retired 2026-09-17; see docs/operations/gui_tui_retirement_checklist.md")
    from shells.frontend.qq_bot.qq_official_bridge import QQQfficialBridge
    pytest.skip("tui retired 2026-09-17; see docs/operations/gui_tui_retirement_checklist.md")
    assert PartnerWorkspaceWindow and PartnerTUI and QQQfficialBridge


def test_message_dedup_is_an_explicit_qq_event(tmp_path):
    from types import SimpleNamespace
    from partner.events.presentation import message_deduplicate
    state = tmp_path / "state"; state.mkdir()
    (state / "qq_chat_history.jsonl").write_text(
        json.dumps({"role": "assistant", "content": "同一个结论", "delivery_acknowledged": True}, ensure_ascii=False) + "\n")
    ctx = SimpleNamespace(instance_workspace=str(tmp_path), channel="qq")
    duplicate = message_deduplicate(ctx, {"previous": {"message": "同一个结论"}})
    assert duplicate["ok"] and not duplicate["should_send"]
    local = message_deduplicate(SimpleNamespace(instance_workspace=str(tmp_path), channel="local"),
                                {"previous": {"message": "同一个结论"}})
    assert local["should_send"]


class BranchAgent(FakeAgent):
    def __init__(self, route: str):
        self.route = route

    def chat(self, prompt, purpose="chat", **kwargs):
        if purpose == "decision_assess_next":
            return json.dumps({"primary_route": self.route,
                               "side_routes": [], "reason": "证据要求进入旁支",
                               "resume_event": "", "next_event_candidates": []}, ensure_ascii=False)
        branch = {
            "learning_question_formulate": '{"question":"哪项外部证据会改变动作？","decision_impact":"选择实现","known":[],"unknown":[],"stop_rule":"两项原始来源"}',
            "learning_source_plan": '{"queries":["event runtime official source"],"source_types":["official"],"primary_sources":[],"crosscheck_rule":"逐项核验","download_plan":[]}',
            "learning_source_read": '{"readings":[{"url":"https://example.org/spec","claims":["bounded events"],"quotes":["bounded events"],"limitations":[]}],"unresolved":[]}',
            "learning_claim_crosscheck": '{"claims":[{"claim":"有界事件可恢复","source_refs":["https://example.org/spec"],"support":true,"contradictions":[],"confidence":0.8}],"unresolved":[]}',
            "learning_synthesize": '{"findings":["采用有界检查点"],"novelty":"可恢复","decision_change":"加入检查点","limitations":[],"evidence_refs":["https://example.org/spec"]}',
            "learning_adoption_candidate": '{"event_type":"project.agent_action","parameters":{},"hypothesis":"检查点减少重放","baseline":{},"success_criteria":[],"rollback":"移除"}',
            "learning_matched_verify": '{"decision":"inconclusive","baseline":{},"candidate":{},"matched_dimensions":[],"reason":"尚无真实匹配执行","evidence_refs":["https://example.org/spec"]}',
            "memory_belief": '{"content":"原始来源支持有界检查点","scope":"project","evidence_refs":["https://example.org/spec"],"confidence":0.8,"counterexample":"无执行对照"}',
            "self_evolution_issue_diagnose": '{"timeline":[],"causal_hypotheses":["状态传递缺失","环境失败","业务假设失败"],"disconfirming_evidence":[],"verified_boundary":"runtime","unknowns":[],"minimum_probe":"匹配执行"}',
            "self_evolution_candidate_propose": '{"candidate_id":"candidate_test","target":"runtime","change":"增加状态传递","causal_hypothesis":"状态传递缺失导致失败","baseline_probe":{},"candidate_probe":{},"success_criteria":["匹配测试通过"],"rollback":"还原","risk":"低"}',
            "self_evolution_candidate_critic": '{"accepted":true,"problems":[],"missing_evidence":["匹配执行"],"required_changes":[],"rollback_trigger":"回归失败"}',
            "memory_habit": '{"content":"先核验状态传递","scope":"runtime","evidence_refs":[],"confidence":0.5,"counterexample":"环境错误"}',
        }
        if purpose in branch:
            return branch[purpose]
        return super().chat(prompt, purpose=purpose, **kwargs)


def _drive(root: Path, service: PartnerApplicationService, agent) -> dict:
    instance = service.list_jobs(limit=1)[0]["assigned_instance"]
    worker = EventWorker(root, instance); worker.adapter = agent
    for _ in range(80):
        job = worker.next_job()
        if not job:
            break
        asyncio.run(worker.run_job_checkpoint(job))
        row = service.list_jobs(limit=1)[0]
        if row["status"] in {"completed", "failed"}:
            return row
    return service.list_jobs(limit=1)[0]


def test_conditional_learning_request_does_not_bypass_evidence_trigger(tmp_path, monkeypatch):
    # Transport fixture only; real source download acceptance is separate.
    from partner.runtime import source_evidence
    import hashlib
    def download_fixture(url, directory):
        directory.mkdir(parents=True, exist_ok=True)
        raw = b'bounded events'
        (directory/'source.bin').write_bytes(raw)
        (directory/'source.txt').write_bytes(raw)
        return {'url':url,'raw_path':str(directory/'source.bin'),
                'text_path':str(directory/'source.txt'), 'sha256':hashlib.sha256(raw).hexdigest(),
                'text_sha256':hashlib.sha256(raw).hexdigest()}
    monkeypatch.setattr(source_evidence, 'fetch', download_fixture)
    root = workspace(tmp_path); service = PartnerApplicationService(root)
    service.submit("推进04项目并在知识不足时学习", channel="local", sender_id="test", persona_hint="04")
    job = _drive(root, service, BranchAgent("active_learning"))
    assert job["status"] == "completed", job
    states = [json.loads(path.read_text()) for path in (root / "state/event_flows").glob("*.json")]
    assert not any(row["flow_type"] == "active_learning" for row in states)
    parent = next(row for row in states if row["flow_type"] == "project_iteration")
    assert parent["node_outputs"]["route"]["semantic_output"]["primary_route"] == "waiting"


def test_conditional_self_evolution_request_requires_reproduced_mechanism_defect(tmp_path):
    root = workspace(tmp_path); service = PartnerApplicationService(root)
    service.submit("推进04项目并在机制失败时自进化", channel="local", sender_id="test", persona_hint="04")
    job = _drive(root, service, BranchAgent("self_evolution"))
    assert job["status"] == "completed", job
    states = [json.loads(path.read_text()) for path in (root / "state/event_flows").glob("*.json")]
    assert not any(row["flow_type"] == "self_evolution" for row in states)
    parent = next(row for row in states if row["flow_type"] == "project_iteration")
    assert parent["node_outputs"]["route"]["semantic_output"]["primary_route"] == "waiting"
