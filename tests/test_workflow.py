"""Tests for data-driven workflows (task graph step 6)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from partner.kernel.tasks import TaskRecord
from partner.orchestration.workflow import (
    Workflow,
    WorkflowError,
    WorkflowRunner,
    WorkflowStep,
    list_workflows,
    load_workflow,
)


def _workflow_dict(**overrides):
    data = {
        "api_version": 1,
        "name": "check_service",
        "description": "Inspect the service and summarise",
        "steps": [
            {"id": "inspect", "kind": "subagent", "prompt": "列出工作区目录"},
            {"id": "summary", "kind": "agent_turn", "prompt": "总结上一步结果",
             "depends_on": ["inspect"]},
        ],
    }
    data.update(overrides)
    return data


def test_from_dict_and_validate_ok():
    workflow = Workflow.from_dict(_workflow_dict())

    assert workflow.validate() == []
    assert [step.step_id for step in workflow.steps] == ["inspect", "summary"]


def test_validation_rejects_missing_prompt():
    workflow = Workflow.from_dict(
        _workflow_dict(steps=[{"id": "inspect", "kind": "subagent"}])
    )
    problems = workflow.validate()
    assert any("prompt is required" in item for item in problems)


def test_validation_rejects_duplicate_and_unknown_dependency():
    workflow = Workflow.from_dict(
        _workflow_dict(steps=[
            {"id": "a", "kind": "subagent", "prompt": "one"},
            {"id": "b", "kind": "subagent", "prompt": "two", "depends_on": ["missing"]},
            {"id": "a", "kind": "subagent", "prompt": "three"},
        ])
    )
    problems = workflow.validate()
    assert any("duplicate step id" in item for item in problems)
    assert any("unknown dependency" in item for item in problems)


def test_validation_rejects_cycles_and_unsupported_kinds():
    workflow = Workflow.from_dict(
        _workflow_dict(steps=[
            {"id": "a", "kind": "subagent", "prompt": "x", "depends_on": ["b"]},
            {"id": "b", "kind": "subagent", "prompt": "y", "depends_on": ["a"]},
            {"id": "c", "kind": "flow", "task_input": {}},
        ])
    )
    problems = workflow.validate()
    assert any("cycle detected" in item for item in problems)
    assert any("not supported" in item for item in problems)


def test_to_graph_marks_readiness():
    workflow = Workflow.from_dict(_workflow_dict())
    graph = workflow.to_graph(root_job_id="job_wf")

    assert graph.root_job_id == "job_wf"
    assert graph.get("inspect").status == "ready"
    assert graph.get("summary").status == "blocked"


def test_run_executes_in_dependency_order_and_persists(tmp_path):
    order: list[str] = []

    def step_runner(task: TaskRecord):
        order.append(task.task_id)
        return ("succeeded", {"text": f"{task.task_id} done"}, {"session_id": "sess_x"}, "")

    runner = WorkflowRunner(tmp_path, step_runner=step_runner)
    record = runner.run(Workflow.from_dict(_workflow_dict()))

    assert order == ["inspect", "summary"]
    assert record["status"] == "completed"
    assert record["steps"]["summary"]["output"]["text"] == "summary done"
    run_files = list((tmp_path / "state" / "workflows" / "runs").glob("*.json"))
    assert len(run_files) == 1


def test_failure_skips_dependents(tmp_path):
    runner = WorkflowRunner(tmp_path, step_runner=lambda task: ("failed", {}, {}, "boom"))
    record = runner.run(Workflow.from_dict(_workflow_dict()))

    assert record["steps"]["inspect"]["status"] == "failed"
    assert record["steps"]["summary"]["status"] == "skipped"
    assert record["status"] == "failed"


def test_invalid_step_status_becomes_failure(tmp_path):
    runner = WorkflowRunner(tmp_path, step_runner=lambda task: ("weird", {}, {}, ""))
    record = runner.run(Workflow.from_dict(_workflow_dict()))
    assert record["steps"]["inspect"]["status"] == "failed"
    assert "invalid status" in record["steps"]["inspect"]["error"]


def test_load_and_list_workflows(tmp_path):
    workflows_dir = tmp_path / "workflows"
    workflows_dir.mkdir()
    (workflows_dir / "a.json").write_text(json.dumps(_workflow_dict()), encoding="utf-8")
    (workflows_dir / "broken.json").write_text("{not json", encoding="utf-8")

    loaded = load_workflow(workflows_dir / "a.json")
    assert loaded.name == "check_service"
    assert [item.name for item in list_workflows(workflows_dir)] == ["check_service"]


def test_load_workflow_errors(tmp_path):
    with pytest.raises(WorkflowError):
        load_workflow(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(WorkflowError):
        load_workflow(bad)


def test_eval_step_requires_candidate_id():
    workflow = Workflow.from_dict(
        _workflow_dict(steps=[{"id": "gate", "kind": "eval", "input": {}}])
    )
    problems = workflow.validate()
    assert any("candidate_id" in item for item in problems)


def test_workflow_step_to_dict_roundtrip():
    workflow = Workflow.from_dict(_workflow_dict(steps=[
        {"id": "a", "kind": "subagent", "prompt": "p", "title": "T",
         "depends_on": [], "input": {"k": 1}, "priority": 10}
    ]))
    again = Workflow.from_dict(workflow.to_dict())
    assert again.to_dict() == workflow.to_dict()


# ---------------------------------------------------------------------------
# P3 (2026-12-09): workflow runs are durable task graphs too
# ---------------------------------------------------------------------------

def test_run_persists_task_graph_and_stays_out_of_dispatch(tmp_path):
    from partner.orchestration.scheduler import TaskScheduler
    from partner.orchestration.task_store import JsonTaskStore

    def step_runner(task: TaskRecord):
        return ("succeeded", {"text": "ok"}, {}, "")

    runner = WorkflowRunner(tmp_path, step_runner=step_runner)
    record = runner.run(Workflow.from_dict(_workflow_dict()))
    run_id = record["run_id"]

    store = JsonTaskStore(tmp_path)
    graph = store.load_task_graph(run_id)
    assert graph is not None
    assert graph.metadata.get("kind") == "workflow"
    assert graph.metadata.get("execution") == "inline"
    assert graph.rollup_status() == "completed"
    assert {task.task_id for task in graph.tasks.values()} == {"inspect", "summary"}
    # The Job worker's scheduler must never claim an inline workflow step.
    scheduler = TaskScheduler(store, worker_id="w1")
    assert scheduler.claim_next() is None


def test_job_view_projects_task_graph(tmp_path):
    from partner.kernel import TaskGraph
    from partner.orchestration.job_bridge import JobTaskBridge
    from partner.web.job_views import _task_graph_projection

    bridge = JobTaskBridge(tmp_path)
    job = SimpleNamespace(
        job_id="job_view", status="running", route="", flow_type="quick_action",
        title="t", request="r", project_id="", report_policy="none",
        intent_contract={}, priority=50, lease_owner="", lease_expiry=0.0,
        fencing_token=0, revision=0, created_at="", updated_at="",
        started_at="", finished_at="", error="", flow_id="flow_x",
        flow_version="1.0.0", message_id="",
    )
    bridge.seed(job)
    projection = _task_graph_projection(tmp_path, "job_view")
    assert projection["graph_id"] == "g_job_view"
    assert [task["task_id"] for task in projection["tasks"]] == ["job_view"]
    # Unknown job degrades to an empty projection, never an exception.
    assert _task_graph_projection(tmp_path, "missing") == {}


# ---------------------------------------------------------------------------
# 2026-12-10: workflow step budget (6 was too small for multi-file reads)
# ---------------------------------------------------------------------------

def test_workflow_step_budget_is_configurable(monkeypatch, tmp_path):
    from partner.kernel.tasks import TaskRecord
    from partner.orchestration import workflow as wf

    captured: dict = {}

    class FakeRunner:
        def __init__(self, workspace, *, model="", max_steps=12, **_kw):
            captured["model"] = model
            captured["max_steps"] = max_steps

        def run(self, prompt, *, title=""):
            return {"status": "done", "text": "ok", "session_id": "sess", "steps": 1}

    monkeypatch.setattr(wf, "SubagentRunner", FakeRunner)
    status, output, _evidence, error = wf.run_scheduled_step(
        tmp_path,
        TaskRecord(task_id="t", kind="agent_turn",
                   input={"prompt": "read files", "max_steps": 20}),
    )
    assert (status, output.get("text"), error) == ("succeeded", "ok", "")
    assert captured["max_steps"] == 20

    monkeypatch.setenv("PARTNER_WORKFLOW_STEP_MAX_STEPS", "18")
    wf.run_scheduled_step(
        tmp_path, TaskRecord(task_id="t2", kind="agent_turn", input={"prompt": "hi"})
    )
    assert captured["max_steps"] == 18
