"""D4: a direct answer closes its pre-created flow instead of leaving an orphan."""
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


def test_direct_answer_marks_precreated_flow_completed(tmp_path, monkeypatch):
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
    worker = SimpleNamespace(root=Path(tmp_path), instance_id="01",
                             _save_job=saved.append, _write_terminal_trace=lambda record: None)
    monkeypatch.setattr(entry_decision, "decide_turn", lambda **kwargs: {
        "mode": "direct_answer", "reply": "直接回答", "plan": []})
    assert EventWorker._apply_entry_decision(worker, job) is True
    assert job.status == "completed" and job.route == "direct_answer"
    assert job.flow_id == flow.flow_id
    closed = store.load(flow.flow_id)
    assert closed.status == "completed"
    assert closed.flow_type == "direct_answer"
    assert closed.ready_node_ids == []
    assert closed.node_summaries["entry_decision"]["outcome"] == "direct_answer"
    assert saved and saved[0].flow_type == "direct_answer"
