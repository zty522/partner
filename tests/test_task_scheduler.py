# -*- coding: utf-8 -*-
"""Contract tests for the task scheduler and the durable JSON task store (step 2)."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from partner.kernel import TaskBudget, TaskGraph, TaskRecord
from partner.orchestration.scheduler import SchedulerError, TaskLease, TaskScheduler
from partner.orchestration.task_store import JsonTaskStore, TaskStoreError


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    return tmp_path / "ws"


@pytest.fixture()
def store(workspace: Path) -> JsonTaskStore:
    return JsonTaskStore(workspace)


def _seed(store: JsonTaskStore, tasks: list[TaskRecord], *, job_id: str = "job_sched") -> TaskGraph:
    graph = TaskGraph.new(job_id)
    for task in tasks:
        graph.add(task)
    graph.refresh_readiness()
    store.save_task_graph(graph)
    return graph


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def test_store_roundtrip_and_delete(store: JsonTaskStore, workspace: Path) -> None:
    graph = _seed(store, [TaskRecord(task_id="a", kind="agent_turn")])
    loaded = store.load_task_graph("job_sched")
    assert loaded is not None
    assert sorted(loaded.tasks) == ["a"]
    assert store.load_task_graph("missing-job") is None
    assert store.list_graphs()[0].root_job_id == "job_sched"
    assert store.delete_task_graph("job_sched") is True
    assert store.load_task_graph("job_sched") is None


def test_store_rejects_corrupt_payload(store: JsonTaskStore, workspace: Path) -> None:
    store.root.mkdir(parents=True, exist_ok=True)
    (store.root / "job_bad.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(TaskStoreError):
        store.load_task_graph("job_bad")


def test_list_ready_tasks_refreshes_and_sorts(store: JsonTaskStore) -> None:
    graph = TaskGraph.new("job_list")
    graph.add(TaskRecord(task_id="low", kind="flow", priority=10))
    graph.add(TaskRecord(task_id="high", kind="flow", priority=90, depends_on=["low"]))
    store.save_task_graph(graph)
    ready = store.list_ready_tasks()
    assert [task.task_id for task in ready] == ["low"]
    store.claim_task("job_list", "low", worker_id="w1")
    store.finish_task("job_list", "low", "succeeded")
    ready = store.list_ready_tasks()
    assert [task.task_id for task in ready] == ["high"]


# ---------------------------------------------------------------------------
# Seeding from legacy jobs
# ---------------------------------------------------------------------------


def test_seed_from_job_is_idempotent(store: JsonTaskStore) -> None:
    scheduler = TaskScheduler(store, worker_id="w0")
    job = {
        "job_id": "job_abc",
        "status": "queued",
        "route": "enqueue_work",
        "flow_type": "project_iteration",
    }
    first = scheduler.seed_from_job(job)
    second = scheduler.seed_from_job(job)
    assert first.root_job_id == "job_abc"
    assert sorted(first.tasks) == ["job_abc"]
    assert second.created_at == first.created_at  # not regenerated
    assert store.load_task_graph("job_abc") is not None


# ---------------------------------------------------------------------------
# Claims
# ---------------------------------------------------------------------------


def test_claim_next_takes_lease_and_marks_running(store: JsonTaskStore) -> None:
    _seed(store, [TaskRecord(task_id="a", kind="flow", priority=80)])
    scheduler = TaskScheduler(store, worker_id="w1")
    lease = scheduler.claim_next()
    assert lease is not None
    assert lease.task_id == "a"
    graph = store.load_task_graph(lease.root_job_id)
    task = graph.get("a")
    assert task.status == "running"
    assert task.lease_owner == "w1"
    assert task.lease_expiry > time.time()
    assert task.fencing_token == 1
    # a second claim must not return the running task
    assert TaskScheduler(store, worker_id="w2").claim_next() is None


def test_claim_priority_and_empty(store: JsonTaskStore) -> None:
    _seed(store, [TaskRecord(task_id="a", kind="flow", priority=10), TaskRecord(task_id="b", kind="flow", priority=99)])
    scheduler = TaskScheduler(store, worker_id="w1")
    assert scheduler.claim_next().task_id == "b"
    assert scheduler.claim_next().task_id == "a"
    assert scheduler.claim_next() is None


# ---------------------------------------------------------------------------
# Completion + readiness cascade
# ---------------------------------------------------------------------------


def test_complete_success_promotes_dependents(store: JsonTaskStore) -> None:
    _seed(
        store,
        [
            TaskRecord(task_id="plan", kind="agent_turn"),
            TaskRecord(task_id="execute", kind="flow", depends_on=["plan"]),
        ],
    )
    scheduler = TaskScheduler(store, worker_id="w1")
    lease = scheduler.claim_next()
    graph = scheduler.complete(lease, status="succeeded", output={"plan": "ok"})
    assert graph.get("plan").status == "succeeded"
    assert graph.get("plan").output == {"plan": "ok"}
    assert graph.get("execute").status == "ready"
    # the dependent can now be claimed
    assert scheduler.claim_next().task_id == "execute"


def test_complete_failure_skips_dependents(store: JsonTaskStore) -> None:
    _seed(
        store,
        [
            TaskRecord(task_id="plan", kind="agent_turn"),
            TaskRecord(task_id="execute", kind="flow", depends_on=["plan"]),
            TaskRecord(task_id="report", kind="report", depends_on=["execute"]),
        ],
    )
    scheduler = TaskScheduler(store, worker_id="w1")
    lease = scheduler.claim_next()
    graph = scheduler.complete(lease, status="failed", error="boom")
    assert graph.get("plan").status == "failed"
    assert graph.get("execute").status == "skipped"
    assert graph.get("report").status == "skipped"
    assert "dependency failed" in graph.get("execute").error
    assert scheduler.claim_next() is None


def test_finish_rejects_foreign_worker(store: JsonTaskStore) -> None:
    _seed(store, [TaskRecord(task_id="a", kind="flow")])
    scheduler = TaskScheduler(store, worker_id="w1")
    lease = scheduler.claim_next()
    with pytest.raises(TaskStoreError):
        store.finish_task(lease.root_job_id, "a", "succeeded", worker_id="someone-else")


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------


def _expire_lease(store: JsonTaskStore, root_job_id: str, task_id: str) -> None:
    graph = store.load_task_graph(root_job_id)
    graph.get(task_id).lease_expiry = time.time() - 10
    store.save_task_graph(graph)


def test_recover_requeues_expired_lease(store: JsonTaskStore) -> None:
    _seed(store, [TaskRecord(task_id="a", kind="flow", budget=TaskBudget(max_attempts=2))])
    scheduler = TaskScheduler(store, worker_id="w1")
    lease = scheduler.claim_next()
    _expire_lease(store, lease.root_job_id, "a")
    assert scheduler.recover() == 1
    graph = store.load_task_graph(lease.root_job_id)
    task = graph.get("a")
    assert task.status == "ready"
    assert "lease expired" in task.error
    # requeued task can be claimed again and attempts keep counting
    again = scheduler.claim_next()
    assert again is not None and again.task_id == "a"
    assert store.load_task_graph(lease.root_job_id).get("a").attempts == 2


def test_recover_fails_after_max_attempts(store: JsonTaskStore) -> None:
    _seed(store, [TaskRecord(task_id="a", kind="flow", budget=TaskBudget(max_attempts=1))])
    scheduler = TaskScheduler(store, worker_id="w1")
    lease = scheduler.claim_next()
    _expire_lease(store, lease.root_job_id, "a")
    assert scheduler.recover() == 1
    task = store.load_task_graph(lease.root_job_id).get("a")
    assert task.status == "failed"
    assert "worker lost" in task.error


# ---------------------------------------------------------------------------
# Cancellation, rollup and run_ready
# ---------------------------------------------------------------------------


def test_cancel_graph_cancels_unfinished_work(store: JsonTaskStore) -> None:
    _seed(
        store,
        [
            TaskRecord(task_id="a", kind="flow"),
            TaskRecord(task_id="b", kind="report", depends_on=["a"]),
        ],
    )
    scheduler = TaskScheduler(store, worker_id="w1")
    graph = scheduler.cancel_graph("job_sched", reason="operator")
    assert graph.get("a").status == "cancelled"
    assert graph.get("b").status == "cancelled"
    assert "operator" in graph.get("b").error
    assert scheduler.claim_next() is None


def test_job_patch_rolls_up_graph_status(store: JsonTaskStore) -> None:
    _seed(store, [TaskRecord(task_id="a", kind="flow")])
    scheduler = TaskScheduler(store, worker_id="w1")
    scheduler.complete(scheduler.claim_next(), status="succeeded")
    patch = scheduler.job_patch("job_sched")
    assert patch["status"] == "completed"
    assert patch["revision"] == 1
    assert patch["started_at"] and patch["finished_at"]


def test_run_ready_executes_and_cascades(store: JsonTaskStore) -> None:
    _seed(
        store,
        [
            TaskRecord(task_id="plan", kind="agent_turn"),
            TaskRecord(task_id="execute", kind="flow", depends_on=["plan"]),
        ],
    )
    scheduler = TaskScheduler(store, worker_id="w1")
    seen: list[str] = []

    def executor(task: TaskRecord, graph: TaskGraph):
        seen.append(task.task_id)
        assert graph.get(task.task_id).status == "running"
        return "succeeded", {"task": task.task_id}, None, ""

    assert scheduler.run_ready(executor, max_tasks=5) == 2
    assert seen == ["plan", "execute"]
    assert scheduler.graph("job_sched").is_complete()


def test_run_ready_turns_executor_exceptions_into_failed(store: JsonTaskStore) -> None:
    _seed(
        store,
        [
            TaskRecord(task_id="a", kind="flow"),
            TaskRecord(task_id="b", kind="report", depends_on=["a"]),
        ],
    )
    scheduler = TaskScheduler(store, worker_id="w1")

    def boom(task: TaskRecord, graph: TaskGraph):
        raise RuntimeError("executor exploded")

    assert scheduler.run_ready(boom, max_tasks=1) == 1
    graph = scheduler.graph("job_sched")
    assert graph.get("a").status == "failed"
    assert "executor exploded" in graph.get("a").error
    assert graph.get("b").status == "skipped"


def test_scheduler_requires_job_id(store: JsonTaskStore) -> None:
    scheduler = TaskScheduler(store)
    with pytest.raises(SchedulerError):
        scheduler.seed_from_job({"status": "queued"})


def test_store_payload_is_json_serialisable(store: JsonTaskStore) -> None:
    _seed(store, [TaskRecord(task_id="a", kind="flow")])
    path = store.root / "job_sched.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["graph_id"] == "g_job_sched"
    assert payload["tasks"][0]["task_id"] == "a"

def test_renew_lease_extends_and_guards_ownership(store: JsonTaskStore) -> None:
    _seed(store, [TaskRecord(task_id="a", kind="flow")])
    claimed = store.claim_task("job_sched", "a", worker_id="w1", lease_seconds=1)
    assert claimed is not None
    first = claimed.lease_expiry
    assert store.renew_lease("job_sched", "a", worker_id="w1", lease_seconds=60) is True
    task = store.load_task_graph("job_sched").get("a")
    assert task.lease_expiry > first
    assert store.renew_lease("job_sched", "a", worker_id="w2", lease_seconds=60) is False
    assert store.renew_lease("missing", "a", worker_id="w1") is False

# ---------------------------------------------------------------------------
# (2026-12-09) Releasing a lease without finishing the task
# ---------------------------------------------------------------------------

def test_release_lease_returns_task_to_ready(store: JsonTaskStore) -> None:
    _seed(store, [TaskRecord(task_id="a", kind="agent_turn")])
    scheduler = TaskScheduler(store, worker_id="w1")
    lease = scheduler.claim_next()
    assert lease is not None
    assert store.load_task_graph("job_sched").tasks["a"].status == "running"

    assert scheduler.release(lease) is True
    task = store.load_task_graph("job_sched").tasks["a"]
    assert task.status == "ready"
    assert task.lease_owner == ""
    assert task.lease_expiry == 0.0
    # The node is claimable again by another worker.
    other = TaskScheduler(store, worker_id="w2")
    assert other.claim_next() is not None


def test_release_lease_refuses_foreign_worker(store: JsonTaskStore) -> None:
    _seed(store, [TaskRecord(task_id="a", kind="agent_turn")])
    scheduler = TaskScheduler(store, worker_id="w1")
    lease = scheduler.claim_next()
    assert lease is not None
    intruder = TaskLease(root_job_id="job_sched", graph_id="", task_id="a",
                         worker_id="w2", lease_seconds=120.0)
    assert scheduler.release(intruder) is False
    assert store.load_task_graph("job_sched").tasks["a"].status == "running"
    assert scheduler.release(lease) is True
