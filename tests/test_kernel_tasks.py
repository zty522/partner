# -*- coding: utf-8 -*-
"""Contract tests for the kernel task-graph model (step 1).

These tests are the executable form of ``docs/spec/task_graph.md``: the status
machine, dependency semantics, budget/evidence serialisation and the legacy
JobRecord compatibility layer.  Self-evolution and the scheduler will both
depend on these rules, so they are frozen here.
"""
from __future__ import annotations

import json

import pytest

from partner.agent.spec_validate import validate as validate_schema
from partner.kernel import (
    JOB_TO_TASK_STATUS,
    TASK_KINDS,
    TASK_STATUSES,
    TASK_TO_JOB_STATUS,
    TaskBudget,
    TaskEvidence,
    TaskGraph,
    TaskGraphStoreLike,
    TaskRecord,
    InvalidTransitionError,
    DuplicateTaskError,
    TaskGraphError,
    UnknownTaskError,
)
from partner.spec.loader import load_schema


def _graph(tasks: list[TaskRecord]) -> TaskGraph:
    graph = TaskGraph.new("job_test")
    for task in tasks:
        graph.add(task)
    return graph


def _task(task_id: str, *, kind: str = "agent_turn", depends_on=()) -> TaskRecord:
    return TaskRecord(task_id=task_id, kind=kind, depends_on=list(depends_on))


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


def test_task_roundtrip_preserves_every_field() -> None:
    task = TaskRecord(
        task_id="analysis",
        root_job_id="job_1",
        parent_task_id="root",
        kind="agent_turn",
        spec_ref="direct_answer@1.2.0",
        title="分析服务状态",
        input={"request": "check"},
        depends_on=["collect"],
        priority=70,
        budget=TaskBudget(max_tokens=4000, max_seconds=90.0, max_steps=6, max_attempts=2),
        evidence=TaskEvidence(
            session_ids=("sess_1",),
            artifacts=("state/a.md",),
            model_calls=3,
            prompt_tokens=120,
            completion_tokens=40,
            elapsed_seconds=12.5,
            notes="ok",
        ),
        acceptance={"max_model_calls": 6},
    )
    payload = task.to_dict()
    restored = TaskRecord.from_dict(payload)
    assert restored == task
    assert json.loads(json.dumps(payload)) == payload


def test_unknown_kind_or_status_are_rejected() -> None:
    with pytest.raises(TaskGraphError):
        TaskRecord.from_dict({"task_id": "x", "kind": "nope", "status": "pending"})
    with pytest.raises(TaskGraphError):
        TaskRecord.from_dict({"task_id": "x", "kind": "flow", "status": "nope"})
    for kind in TASK_KINDS:
        assert TaskRecord.from_dict({"task_id": "x", "kind": kind, "status": "pending"}).kind == kind
    for status in TASK_STATUSES:
        assert TaskRecord.from_dict({"task_id": "x", "kind": "flow", "status": status}).status == status


def test_budget_flags_exhaustion_and_defaults() -> None:
    budget = TaskBudget(max_tokens=1000, max_seconds=10.0, max_steps=3)
    assert not budget.exhausted(model_calls=2, elapsed_seconds=9.0)
    assert budget.exhausted(model_calls=3, elapsed_seconds=0.0)
    assert budget.exhausted(model_calls=0, elapsed_seconds=10.0)
    assert TaskBudget.from_dict({}).max_attempts == 1
    assert TaskBudget.from_dict({"max_attempts": 0}).max_attempts == 1


# ---------------------------------------------------------------------------
# Status machine
# ---------------------------------------------------------------------------


def test_status_machine_sets_timeline_and_blocks_after_terminal() -> None:
    task = _task("step")
    task.transition("ready")
    task.transition("running")
    assert task.started_at
    assert task.attempts == 1
    task.transition("succeeded")
    assert task.finished_at
    assert task.is_terminal and task.is_success
    assert task.lease_owner == ""
    with pytest.raises(InvalidTransitionError):
        task.transition("running")
    with pytest.raises(InvalidTransitionError):
        _task("other").transition("does-not-exist")


def test_running_can_be_requeued_to_ready_for_lease_recovery() -> None:
    task = _task("retry-me")
    task.transition("ready")
    task.transition("running")
    task.transition("ready")  # lease expired, scheduler requeues
    assert task.status == "ready"
    task.transition("running")
    assert task.attempts == 2


# ---------------------------------------------------------------------------
# Graph structure
# ---------------------------------------------------------------------------


def test_duplicate_and_unknown_task_ids() -> None:
    graph = _graph([_task("a")])
    with pytest.raises(DuplicateTaskError):
        graph.add(_task("a"))
    with pytest.raises(UnknownTaskError):
        graph.get("missing")


def test_validate_detects_missing_dependency_and_cycles() -> None:
    graph = _graph([_task("a", depends_on=["ghost"])])
    assert any("unknown dependency" in problem for problem in graph.validate())

    cyclic = _graph([_task("a", depends_on=["b"]), _task("b", depends_on=["a"])])
    problems = cyclic.validate()
    assert any(problem.startswith("dependency cycle") for problem in problems)
    with pytest.raises(TaskGraphError):
        cyclic.topological_order()


def test_remove_refuses_task_with_dependents() -> None:
    graph = _graph([_task("a"), _task("b", depends_on=["a"])])
    with pytest.raises(TaskGraphError):
        graph.remove("a")
    graph.remove("b")
    graph.remove("a")
    assert graph.tasks == {}


def test_topological_order_respects_dependencies() -> None:
    graph = _graph(
        [
            _task("summary", depends_on=["retrieve", "analyze"]),
            _task("analyze", depends_on=["retrieve"]),
            _task("retrieve"),
        ]
    )
    order = graph.topological_order()
    assert order.index("retrieve") < order.index("analyze") < order.index("summary")


# ---------------------------------------------------------------------------
# Scheduling semantics
# ---------------------------------------------------------------------------


def test_refresh_readiness_promotes_and_cascades() -> None:
    graph = _graph(
        [
            _task("collect"),
            _task("analyze", depends_on=["collect"]),
            _task("report", depends_on=["analyze"]),
        ]
    )
    # dependencies are pending, so analyze/report are blocked, collect is ready
    graph.refresh_readiness()
    assert graph.get("collect").status == "ready"
    assert graph.get("analyze").status == "blocked"
    assert graph.get("report").status == "blocked"

    graph.get("collect").transition("running")
    graph.get("collect").transition("succeeded")
    graph.refresh_readiness()
    assert graph.get("analyze").status == "ready"

    # a failure cascades to every dependent
    graph.get("analyze").transition("running")
    graph.get("analyze").transition("failed", error="boom")
    graph.refresh_readiness()
    assert graph.get("report").status == "skipped"
    assert "dependency failed" in graph.get("report").error


def test_ready_tasks_follow_priority_then_creation_order() -> None:
    graph = _graph(
        [
            _task("low"),
            _task("high"),
            _task("mid"),
        ]
    )
    graph.get("high").priority = 90
    graph.get("mid").priority = 60
    graph.refresh_readiness()
    assert [task.task_id for task in graph.ready_tasks()] == ["high", "mid", "low"]
    assert graph.next_task().task_id == "high"


def test_summary_and_rollup_status() -> None:
    graph = _graph([_task("a"), _task("b", depends_on=["a"])])
    graph.refresh_readiness()
    graph.get("a").transition("running").transition("succeeded")
    assert graph.summary()["by_status"]["succeeded"] == 1
    graph.refresh_readiness()
    assert graph.rollup_status() in {"dispatched", "running"}
    graph.get("b").transition("running").transition("succeeded")
    assert graph.is_complete()
    assert graph.rollup_status() == "completed"
    assert graph.summary()["is_complete"] is True


# ---------------------------------------------------------------------------
# Legacy Job compatibility
# ---------------------------------------------------------------------------


def test_from_job_record_wraps_a_completed_flow_job() -> None:
    job = {
        "job_id": "job_abc",
        "status": "completed",
        "route": "enqueue_work",
        "flow_type": "project_iteration",
        "title": "服务状态简报",
        "request": "check web service",
        "project_id": "literature_github_learning",
        "intent_contract": {
            "mode": "project_iteration",
            "execution_constraints": {"report_pdf": False},
            "request_budget": {"max_tokens": 200000, "max_seconds": 3600, "max_steps": 20},
        },
    }
    graph = TaskGraph.from_job_record(job)
    assert graph.root_job_id == "job_abc"
    assert len(graph.tasks) == 1
    task = graph.get("job_abc")
    assert task.kind == "flow"
    assert task.spec_ref == "project_iteration"
    assert task.status == "succeeded"
    assert task.budget.max_tokens == 200000
    assert task.budget.max_steps == 20
    assert task.input["mode"] == "project_iteration"
    assert graph.rollup_status() == "completed"
    assert graph.to_dict()["tasks"][0]["task_id"] == "job_abc"


def test_from_job_record_maps_queued_and_direct_answer() -> None:
    queued = TaskGraph.from_job_record({"job_id": "job_q", "status": "queued", "route": "direct_answer"})
    task = queued.get("job_q")
    assert task.kind == "agent_turn"
    assert task.status == "pending"
    assert queued.legacy_job_patch()["status"] == "queued"


def test_job_status_maps_are_lossless_for_legacy_values() -> None:
    for job_status, task_status in JOB_TO_TASK_STATUS.items():
        assert task_status in TASK_STATUSES
        assert TASK_TO_JOB_STATUS[task_status] in JOB_TO_TASK_STATUS
    assert JOB_TO_TASK_STATUS["completed"] == "succeeded"
    assert TASK_TO_JOB_STATUS["succeeded"] == "completed"


# ---------------------------------------------------------------------------
# Schema + protocol surface
# ---------------------------------------------------------------------------


def test_graph_payload_matches_the_public_schema() -> None:
    graph = _graph(
        [
            _task("agent", kind="agent_turn"),
            _task("flow", kind="flow", depends_on=["agent"]),
        ]
    )
    graph.get("agent").transition("ready")
    payload = graph.to_dict()
    errors = validate_schema(payload, load_schema("task_graph"))
    assert errors == [], errors

    broken = graph.to_dict()
    del broken["tasks"][0]["task_id"]
    assert validate_schema(broken, load_schema("task_graph"))


def test_task_graph_store_protocol_is_structural() -> None:
    class DummyStore:
        def __init__(self) -> None:
            self.saved = {}

        def save_task_graph(self, graph) -> None:
            self.saved[graph.root_job_id] = graph

        def load_task_graph(self, root_job_id: str):
            return self.saved.get(root_job_id)

        def list_ready_tasks(self, *, limit: int = 20):
            return []

    store = DummyStore()
    assert isinstance(store, TaskGraphStoreLike)
    graph = _graph([_task("a")])
    store.save_task_graph(graph)
    assert store.load_task_graph("job_test") is graph
