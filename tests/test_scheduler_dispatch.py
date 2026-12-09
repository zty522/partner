"""Regression: the task-graph scheduler can drive the worker dispatch loop.

``EventWorker`` keeps the JSON Job queue as its default dispatch path.  With
``PARTNER_TASK_SCHEDULER=1`` shared workers claim ready task-graph tasks with a
durable lease, then drive the same Job executor and finish the task with the
Job's terminal status.  These tests pin the production helpers on a stubbed
worker: no model calls, no event execution, no network.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import MethodType, SimpleNamespace

from partner.kernel.jobs import JobRecord
from partner.kernel.tasks import TaskGraph
from partner.orchestration.task_store import JsonTaskStore


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _make_job(**overrides) -> JobRecord:
    data = {
        "job_id": "job_sched_test",
        "status": "queued",
        "request": "collect the workspace status",
        "flow_id": "flow_test",
        "flow_type": "project_iteration",
        "channel": "web",
        "created_at": _now(),
        "updated_at": _now(),
    }
    data.update(overrides)
    return JobRecord(**data)


def _write_job(jobs_dir: Path, job: JobRecord) -> Path:
    jobs_dir.mkdir(parents=True, exist_ok=True)
    path = jobs_dir / f"{job.job_id}.json"
    path.write_text(json.dumps(job.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _stub_worker(root: Path, jobs_dir: Path) -> SimpleNamespace:
    from partner.runtime.event_worker import EventWorker

    worker = SimpleNamespace()
    worker.root = root
    worker.instance_id = "shared-0"
    worker.shared_mode = True
    worker.jobs_dir = jobs_dir
    worker.scheduler_mode = True
    worker._scheduler_lease = None
    worker._scheduler_obj = None
    worker._lock_held = None
    worker._stopping = False
    # (2026-12-09) scheduler-mode claims now also take the authoritative per-Job
    # lease; the stub grants it and records the claim id like the real patched
    # implementation does.
    def _acquire(job_id):
        worker._lock_held = job_id
        return True

    worker._try_acquire_lock = _acquire
    for name in (
        "_task_scheduler",
        "_task_status_for_job",
        "_claim_scheduled_job",
        "_finish_scheduled_job",
        "_seed_queued_jobs",
        "_load_job",
        "_save_job",
        "_task_graph_bridge",
    ):
        setattr(worker, name, MethodType(getattr(EventWorker, name), worker))
    return worker


def test_task_status_mapping():
    worker = _stub_worker(Path("/tmp/ws"), Path("/tmp/ws/jobs"))

    assert worker._task_status_for_job(_make_job(status="completed")) == "succeeded"
    assert worker._task_status_for_job(_make_job(status="failed")) == "failed"
    assert worker._task_status_for_job(_make_job(status="cancelled")) == "cancelled"
    assert worker._task_status_for_job(_make_job(status="paused")) == "ready"
    assert worker._task_status_for_job(_make_job(status="running")) == "ready"


def test_claim_runs_the_seeded_task_and_finish_completes_it(tmp_path):
    root = tmp_path / "ws"
    jobs_dir = root / "state" / "application" / "jobs"
    job = _make_job()
    _write_job(jobs_dir, job)
    store = JsonTaskStore(root)
    store.save_task_graph(TaskGraph.from_job_record(job))

    worker = _stub_worker(root, jobs_dir)
    claimed = worker._claim_scheduled_job()

    assert claimed is not None and claimed.job_id == job.job_id
    assert claimed.status == "running"
    graph = store.load_task_graph(job.job_id)
    tasks = list(graph.tasks.values()) if graph else []
    assert tasks and tasks[0].status == "running"
    assert tasks[0].lease_owner

    claimed.status = "completed"
    worker._finish_scheduled_job(claimed)

    graph = store.load_task_graph(job.job_id)
    assert graph is not None
    task = list(graph.tasks.values())[0]
    assert task.status == "succeeded"
    assert task.output["status"] == "completed"
    assert graph.rollup_status() == "completed"
    assert worker._scheduler_lease is None


def test_claim_without_a_job_record_fails_the_task(tmp_path):
    root = tmp_path / "ws"
    jobs_dir = root / "state" / "application" / "jobs"
    job = _make_job(job_id="job_ghost")
    store = JsonTaskStore(root)
    store.save_task_graph(TaskGraph.from_job_record(job))

    worker = _stub_worker(root, jobs_dir)
    assert worker._claim_scheduled_job() is None

    graph = store.load_task_graph("job_ghost")
    assert graph is not None
    assert list(graph.tasks.values())[0].status == "failed"
    assert list(graph.tasks.values())[0].error


def test_seed_queued_jobs_mirrors_waiting_jobs(tmp_path):
    root = tmp_path / "ws"
    jobs_dir = root / "state" / "application" / "jobs"
    job = _make_job(job_id="job_seed_me")
    _write_job(jobs_dir, job)

    worker = _stub_worker(root, jobs_dir)
    worker._queue_jobs = lambda: [(job, jobs_dir / f"{job.job_id}.json")]
    seeded = worker._seed_queued_jobs()

    assert seeded == 1
    graph = JsonTaskStore(root).load_task_graph("job_seed_me")
    assert graph is not None
    assert list(graph.tasks.values())[0].kind == "flow"
    assert list(graph.tasks.values())[0].spec_ref == "project_iteration"

def test_seeded_queue_job_is_claimable(tmp_path):
    """A queued Job normalises to a ready task so the scheduler can claim it."""

    root = tmp_path / "ws"
    jobs_dir = root / "state" / "application" / "jobs"
    job = _make_job(job_id="job_claimable")
    _write_job(jobs_dir, job)

    worker = _stub_worker(root, jobs_dir)
    worker._queue_jobs = lambda: [(job, jobs_dir / f"{job.job_id}.json")]
    assert worker._seed_queued_jobs() == 1

    store = JsonTaskStore(root)
    graph = store.load_task_graph("job_claimable")
    task = list(graph.tasks.values())[0]
    assert task.status == "ready"
    assert task.attempts == 0

    claimed = worker._claim_scheduled_job()
    assert claimed is not None and claimed.job_id == "job_claimable"
    graph = store.load_task_graph("job_claimable")
    task = list(graph.tasks.values())[0]
    assert task.status == "running"
    assert task.attempts == 1
    assert task.lease_owner

def test_claim_releases_task_when_job_lease_is_held_elsewhere(tmp_path):
    """Scheduler lease alone must not authorise a Job another worker owns."""

    root = tmp_path / "ws"
    jobs_dir = root / "state" / "application" / "jobs"
    job = _make_job(job_id="job_taken")
    _write_job(jobs_dir, job)
    store = JsonTaskStore(root)
    store.save_task_graph(TaskGraph.from_job_record(job))

    worker = _stub_worker(root, jobs_dir)
    worker._try_acquire_lock = lambda job_id: False
    assert worker._claim_scheduled_job() is None
    assert worker._scheduler_lease is None

    graph = store.load_task_graph("job_taken")
    task = list(graph.tasks.values())[0]
    assert task.status == "ready"
    assert task.lease_owner == ""


# ---------------------------------------------------------------------------
# P1 (2026-12-09): task-graph dispatch is the default for shared workers
# ---------------------------------------------------------------------------

def test_scheduler_mode_is_default_on_for_shared_workers(monkeypatch):
    from partner.runtime.event_worker import _scheduler_mode_enabled

    monkeypatch.delenv("PARTNER_TASK_SCHEDULER", raising=False)
    assert _scheduler_mode_enabled(True) is True
    for value in ("1", "true", "yes", "on", ""):
        assert _scheduler_mode_enabled(True, value) is True
    # Bounded diagnostic workers keep the queue path.
    assert _scheduler_mode_enabled(False) is False
    assert _scheduler_mode_enabled(False, "1") is False


def test_queue_path_stays_available_as_rollback_switch(monkeypatch):
    from partner.runtime.event_worker import _scheduler_mode_enabled

    for value in ("0", "false", "no", "off", "queue", " OFF "):
        assert _scheduler_mode_enabled(True, value) is False, value
    monkeypatch.setenv("PARTNER_TASK_SCHEDULER", "0")
    assert _scheduler_mode_enabled(True) is False
