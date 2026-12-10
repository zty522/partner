"""Regression: one live worker owns a Job; a peer must not terminalize it."""
import time

from partner.runtime.event_worker import _has_live_other_lease


def _record(owner: str, expiry: float) -> dict:
    return {"lease_owner": owner, "lease_expiry": expiry}


def test_live_other_lease_blocks_isolation():
    record = _record("shared-01-111-abc", time.time() + 60)
    assert _has_live_other_lease(record, "shared-01-222-def") is True


def test_own_lease_does_not_block():
    record = _record("shared-01-111-abc", time.time() + 60)
    assert _has_live_other_lease(record, "shared-01-111-abc") is False


def test_expired_other_lease_does_not_block():
    record = _record("shared-01-111-abc", time.time() - 5)
    assert _has_live_other_lease(record, "shared-01-222-def") is False


def test_missing_lease_does_not_block():
    assert _has_live_other_lease(None, "x") is False
    assert _has_live_other_lease({}, "x") is False


def test_unparsable_expiry_does_not_block():
    record = {"lease_owner": "shared-01-111-abc", "lease_expiry": "not-a-number"}
    assert _has_live_other_lease(record, "shared-01-222-def") is False


# ---------------------------------------------------------------------------
# (2026-12-09) Scheduler-mode claim must take the authoritative per-Job lease
# ---------------------------------------------------------------------------

class _FakeScheduler:
    def __init__(self) -> None:
        self.released: list = []
        self.completed: list = []

    def claim_next(self, *, root_only: bool = False, dispatch: str = "any"):
        from partner.orchestration.scheduler import TaskLease

        self.root_only = root_only
        self.dispatch = dispatch
        return TaskLease(root_job_id="job_1", graph_id="", task_id="job_1",
                         worker_id="w1", lease_seconds=120.0)

    def release(self, lease):
        self.released.append(lease)
        return True

    def complete(self, lease, **kwargs):
        self.completed.append((lease, kwargs))
        return None


def _bare_worker(tmp_path, *, lock_ok: bool):
    from partner.kernel.jobs import JobRecord
    from partner.runtime.event_worker import EventWorker

    worker = EventWorker.__new__(EventWorker)
    worker.root = tmp_path
    worker.instance_id = "shared-01"
    worker.jobs_dir = tmp_path / "state/application/jobs"
    worker.jobs_dir.mkdir(parents=True, exist_ok=True)
    worker._scheduler_lease = None
    worker._lock_held = None
    job = JobRecord(job_id="job_1", status="queued", flow_id="flow_x")
    scheduler = _FakeScheduler()
    worker._task_scheduler = lambda: scheduler
    worker._load_job = lambda path: job
    worker._try_acquire_lock = lambda job_id: lock_ok
    worker._save_job = lambda value: None
    return worker, scheduler, job


def test_scheduler_claim_conflict_releases_task_lease(tmp_path):
    worker, scheduler, _job = _bare_worker(tmp_path, lock_ok=False)
    assert worker._claim_scheduled_job() is None
    # The task-graph lease must be given back, not left running under a fake owner.
    assert len(scheduler.released) == 1
    assert scheduler.completed == []
    assert worker._scheduler_lease is None
    assert worker._lock_held is None


def test_scheduler_claim_takes_job_lease_on_success(tmp_path):
    worker, scheduler, job = _bare_worker(tmp_path, lock_ok=True)
    assert worker._claim_scheduled_job() is job
    assert scheduler.released == []
    assert worker._scheduler_lease is not None
    assert worker._lock_held == "job_1"
    assert job.status == "running"
