"""U1/U2: a direct answer runs a real direct_answer flow (no orphan / no direct finish)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from partner.event_fabric import EventFlowController, EventFlowStore, build_catalog
from partner.event_flows.registry import build_flow_registry
from partner.kernel.jobs import JobRecord
from partner.runtime.event_worker import EventWorker


def _job(**overrides) -> JobRecord:
    data = {
        "job_id": "job_direct_flow", "status": "queued",
        "request": "你好，介绍一下你自己", "flow_id": "flow_test",
        "flow_type": "project_iteration", "channel": "web",
        "intent_contract": {"entry": "turn", "entry_provider": "adream"},
        "created_at": "2026-12-15T00:00:00+00:00",
        "updated_at": "2026-12-15T00:00:00+00:00",
    }
    data.update(overrides)
    return JobRecord(**data)


def test_direct_answer_switches_to_real_flow_and_keeps_job_running(tmp_path, monkeypatch):
    from partner.runtime import entry_decision

    store = EventFlowStore(tmp_path)
    flows = build_flow_registry(str(tmp_path))
    catalog = build_catalog(workspace=str(tmp_path))
    flow = EventFlowController(store).start(
        flows.get("project_iteration"), catalog_version=catalog.version,
        builtin_catalog_version=catalog.builtin_version, task_id="job_direct_flow",
        project_id="p", instance_id="01")
    flow.root_event_id = "evt_direct"
    store.save(flow)
    job = _job(flow_id=flow.flow_id)
    saved: list[JobRecord] = []
    worker = SimpleNamespace(root=Path(tmp_path), instance_id="01", store=store, flows=flows,
                             _save_job=saved.append, _write_terminal_trace=lambda record: None)
    monkeypatch.setattr(entry_decision, "decide_turn", lambda **kwargs: {
        "mode": "direct_answer", "reply": "直接回答", "plan": []})
    assert EventWorker._apply_entry_decision(worker, job) is False
    assert job.status == "queued" and job.route == "direct_answer"
    assert job.flow_id != flow.flow_id
    old = store.load(flow.flow_id)
    assert old.status == "cancelled" and old.run_context.get("superseded_by") == job.flow_id
    new = store.load(job.flow_id)
    assert new.flow_type == "direct_answer"
    assert [n.node_id for n in flows.get("direct_answer").nodes] == ["compose", "send", "delivery_verify"]
    assert job.intent_contract["entry_reply"] == "直接回答"
    assert saved and saved[0].flow_type == "direct_answer"
