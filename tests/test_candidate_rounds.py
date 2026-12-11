"""Multi-candidate round helpers: plan extraction, generic requests, no topic hardcoding."""
from __future__ import annotations

from partner.runtime.candidate_rounds import (candidate_request, planned_flows,
                                              selector_request)


def test_planned_flows_dedupes_and_accepts_string_rows():
    output = {"semantic_output": {"flows": [
        {"flow": "active_learning", "goal": "检索", "acceptance": ["来源"]},
        {"flow": "active_learning", "goal": "检索", "acceptance": ["来源"]},
        "project_iteration",
    ]}}
    rows = planned_flows(output)
    assert [row["flow"] for row in rows] == ["active_learning", "project_iteration"]
    assert rows[0]["acceptance"] == ["来源"]


def test_candidate_and_selector_requests_are_generic():
    flow = {"flow": "active_learning", "goal": "查文献", "acceptance": ["至少3篇"]}
    request = candidate_request("研究超声", 2, 0, 2, flow, prev_evidence=["/tmp/a"])
    assert "候选 1/2" in request and "查文献" in request and "不得把候选结果说成已定稿" in request
    selector = selector_request("研究超声", 2, [
        {"job_id": "job_a", "flow_type": "active_learning", "status": "completed",
         "summary": "候选A", "message": "候选A的发现", "files": ["/tmp/a.md"],
         "verify": {"business_delta": True}}])
    assert "候选选择" in selector and "job_a" in selector and "明确拒绝" in selector
    assert "候选A的发现" in selector and "/tmp/a.md" in selector


def _parent_job():
    from partner.kernel.jobs import JobRecord
    return JobRecord(job_id="job_parent", project_id="p", title="t", request="研究项目",
                     root_event_id="root_1", channel="web", sender_id="web:u:01",
                     origin_instance="01", assigned_instance="01",
                     intake_instance_id="01", status="completed",
                     intent_contract={"original_request": "研究项目",
                                       "web_conversation_id": "conv_x",
                                       "web_message_id": "msg_x"})


def test_enqueue_candidate_round_starts_registry_flows_only():
    from types import SimpleNamespace
    from partner.runtime.worker_iteration import IterationMixin

    worker = IterationMixin()
    started = []
    worker.flows = {"active_learning": SimpleNamespace(flow_type="active_learning"),
                    "project_iteration": SimpleNamespace(flow_type="project_iteration")}
    worker.catalog = SimpleNamespace(version="v1", builtin_version="b1")
    worker.controller = SimpleNamespace(start=lambda definition, **kwargs: SimpleNamespace(
        flow_id="flow_" + kwargs["task_id"], flow_type=definition.flow_type,
        ready_node_ids=["n1"], root_event_id=""))
    worker.store = SimpleNamespace(save=lambda state: None)
    worker._enqueue_followup = lambda job: started.append(job)
    flows = [{"flow": "active_learning", "goal": "检索"}, {"flow": "project_iteration", "goal": "实验"}]
    assert worker._enqueue_candidate_round(_parent_job(), flows, 2, 3, "", [], "") is True
    assert len(started) == 2
    contracts = [job.intent_contract for job in started]
    assert {row["candidate_flow"] for row in contracts} == {"active_learning", "project_iteration"}
    assert all(row.get("candidate_group") for row in contracts)


def test_finish_candidate_group_enqueues_one_selector(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from partner.kernel import storage
    from partner.runtime.worker_iteration import IterationMixin

    group = "candgrp_test"
    rows = [
        {"job_id": "job_a", "status": "completed", "flow_id": "flow_a", "flow_type": "active_learning",
         "intent_contract": {"candidate_group": group}},
        {"job_id": "job_b", "status": "failed", "flow_id": "flow_b", "flow_type": "project_iteration",
         "intent_contract": {"candidate_group": group}},
    ]
    seen = {}
    def fake_related(root, root_event_id, **kwargs):
        seen.update(kwargs)
        return rows
    monkeypatch.setattr(storage, "related_jobs", fake_related)
    monkeypatch.setattr(storage, "job_repository", lambda root: SimpleNamespace(get_record=lambda job_id: None))
    worker = IterationMixin()
    worker.root = tmp_path
    worker.flows = {"project_iteration": SimpleNamespace(flow_type="project_iteration")}
    worker.catalog = SimpleNamespace(version="v1", builtin_version="b1")
    worker.controller = SimpleNamespace(start=lambda definition, **kwargs: SimpleNamespace(
        flow_id="flow_sel", flow_type="project_iteration", ready_node_ids=["n1"], root_event_id=""))
    worker.store = SimpleNamespace(
        save=lambda state: None,
        load=lambda flow_id: SimpleNamespace(node_outputs={
            "verify": {"semantic_output": {"business_delta": flow_id == "flow_a"}},
            "execute": {"summary": "候选 " + flow_id}}))
    started = []
    worker._enqueue_followup = lambda job: started.append(job)
    job = _parent_job()
    job.intent_contract.update({"candidate_group": group, "round": 2})
    worker._finish_candidate_group(job)
    assert len(started) == 1
    selector = started[0]
    assert selector.intent_contract["candidate_selector_for"] == group
    assert selector.intent_contract["continuation_round"] == 2
    assert "候选选择" in selector.request
    assert seen.get("flow_type") is None  # candidates are active_learning, not project_iteration
