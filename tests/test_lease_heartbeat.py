"""Lease heartbeat (2026-12-16): transient renew errors must not cancel jobs.

The desktop-excel incident: a brief DB/IO failure in the 2nd heartbeat was
treated as an explicit lease loss -> in-flight CUA turn cancelled -> handler
result lost -> recovery replayed non-idempotent desktop actions.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from types import MethodType, SimpleNamespace

import pytest

from partner.index import worker_patch
from partner.index.worker_patch import renew_lease_for_worker
from partner.runtime.event_worker import EventWorker
from partner.runtime.lease_heartbeat import LeaseDecision, LeaseHeartbeat, LeaseLostError


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# ---------------------------------------------------------------------------
# Pure policy: transient vs explicit loss
# ---------------------------------------------------------------------------
def test_transient_errors_retry_then_recover_without_loss():
    clock = FakeClock()
    calls = {"db": 0}

    def db_renew():
        calls["db"] += 1
        if calls["db"] <= 2:
            raise RuntimeError("database is locked")
        return True

    hb = LeaseHeartbeat(db_renew=db_renew, db_extend_seconds=300, safety_margin_seconds=20,
                        clock=clock, retry_delays=(2, 5, 10))
    d1 = hb.check()
    assert d1.action == "retry" and d1.transient and "database is locked" in d1.reason
    assert hb.next_wait(d1) == 2
    clock.advance(2)
    d2 = hb.check()
    assert d2.action == "retry" and d2.transient
    assert hb.next_wait(d2) == 5
    clock.advance(5)
    d3 = hb.check()
    assert d3.action == "ok" and not d3.transient
    assert hb.next_wait(d3) == 10
    assert calls["db"] == 3


def test_explicit_false_is_immediate_loss():
    clock = FakeClock()
    hb = LeaseHeartbeat(db_renew=lambda: False, clock=clock)
    d = hb.check()
    assert d.action == "lost" and "rejected" in d.reason


def test_scheduler_explicit_false_is_loss_and_scheduler_exception_is_transient():
    clock = FakeClock()
    hb = LeaseHeartbeat(scheduler_renew=lambda: False, clock=clock)
    d = hb.check()
    assert d.action == "lost" and "scheduler" in d.reason

    def boom():
        raise OSError("lock file busy")

    hb2 = LeaseHeartbeat(scheduler_renew=boom, scheduler_lease_seconds=120,
                         safety_margin_seconds=20, clock=clock)
    d2 = hb2.check()
    assert d2.action == "retry" and "lock file busy" in d2.reason


def test_transient_persisting_past_safe_window_becomes_loss():
    clock = FakeClock()
    hb = LeaseHeartbeat(db_renew=lambda: (_ for _ in ()).throw(OSError("io error")),
                        db_extend_seconds=300, safety_margin_seconds=20,
                        clock=clock, retry_delays=(2, 5, 10))
    assert hb.check().action == "retry"
    clock.advance(279)  # still inside 280s safe window
    assert hb.check().action == "retry"
    clock.advance(2)  # 281s > 280s -> must give up to avoid a double owner
    d = hb.check()
    assert d.action == "lost" and "safe window" in d.reason


def test_lease_lost_error_is_explicit_loss():
    hb = LeaseHeartbeat(db_renew=lambda: (_ for _ in ()).throw(LeaseLostError("owner mismatch")))
    d = hb.check()
    assert d.action == "lost" and "owner mismatch" in d.reason


def test_run_retries_transient_and_stops_cleanly_without_cancel():
    clock = FakeClock()
    calls = {"n": 0}
    cancelled = []

    def db_renew():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("temporary busy")
        return True

    hb = LeaseHeartbeat(db_renew=db_renew, db_extend_seconds=300, safety_margin_seconds=20,
                        clock=clock, interval=0.02, retry_delays=(0.02,))
    stop = threading.Event()
    thread = threading.Thread(target=hb.run, args=(stop, cancelled.append), daemon=True)
    thread.start()
    time.sleep(0.14)
    stop.set()
    thread.join(timeout=3)
    assert not thread.is_alive()
    assert cancelled == [], "transient error must not cancel the in-flight job"
    assert calls["n"] >= 2


# ---------------------------------------------------------------------------
# _renew_lease: log + distinguish transient vs rejected
# ---------------------------------------------------------------------------
def test_renew_lease_for_worker_raises_transient_error_and_logs(monkeypatch, caplog):
    class Repo:
        def renew_lease(self, *a, **k):
            raise RuntimeError("database is locked")

    monkeypatch.setattr("partner.index.job_repository.init", lambda root: Repo())
    worker = SimpleNamespace(root="/tmp/ws", _db_lease_job_id="job_1",
                             _db_lease_owner="owner-1", _db_lease_token=7)
    with caplog.at_level(logging.WARNING, logger="partner.index.worker_patch"):
        with pytest.raises(RuntimeError, match="database is locked"):
            renew_lease_for_worker(worker)
    assert any("DB lease renew raised" in r.message for r in caplog.records)
    assert any("database is locked" in r.message for r in caplog.records)


def test_renew_lease_for_worker_rejected_becomes_lease_lost(monkeypatch, caplog):
    class Repo:
        def renew_lease(self, *a, **k):
            return False

    monkeypatch.setattr("partner.index.job_repository.init", lambda root: Repo())
    worker = SimpleNamespace(root="/tmp/ws", _db_lease_job_id="job_1",
                             _db_lease_owner="owner-1", _db_lease_token=7)
    with caplog.at_level(logging.WARNING, logger="partner.index.worker_patch"):
        with pytest.raises(LeaseLostError):
            renew_lease_for_worker(worker)
    assert any("DB lease renew rejected" in r.message for r in caplog.records)


def test_renew_lease_for_worker_requires_identity():
    with pytest.raises(LeaseLostError):
        renew_lease_for_worker(SimpleNamespace(root="/tmp/ws"))


# ---------------------------------------------------------------------------
# Worker integration: slot survives transient failure; explicit loss cancels
# ---------------------------------------------------------------------------
def _lease_worker(*, renew, sleep=0.3, **overrides):
    worker = SimpleNamespace()
    worker.root = "/tmp/ws"
    worker._db_lease_owner = "owner-test"
    worker._db_lease_token = 1
    worker._db_lease_job_id = "job_test"
    worker._lease_lost = False
    worker._stopping = False
    worker.scheduler_mode = False
    worker._scheduler_lease = None
    worker.heartbeat_interval_seconds = 0.02
    worker.heartbeat_retry_delays = (0.02,)
    worker.heartbeat_db_extend_seconds = 0.2
    worker.heartbeat_scheduler_lease_seconds = 0.2
    worker.heartbeat_safety_margin_seconds = 0.05
    worker._renew_lease = renew
    state = {"cancelled": False, "completed": False}

    async def run_to_terminal(job):
        try:
            await asyncio.sleep(sleep)
            state["completed"] = True
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    worker._run_job_to_terminal = run_to_terminal
    for key, value in overrides.items():
        setattr(worker, key, value)
    worker._run_with_lease = MethodType(EventWorker._run_with_lease, worker)
    job = SimpleNamespace(job_id="job_test", flow_id="flow_test", current_event_id="computer_use")
    return worker, state, job


def test_worker_transient_renew_error_keeps_job_running(caplog):
    calls = {"n": 0}

    def renew():
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("database is locked")
        return True

    worker, state, job = _lease_worker(renew=renew, sleep=0.25)
    with caplog.at_level(logging.WARNING, logger="partner.runtime.event_worker"):
        asyncio.run(worker._run_with_lease(job))
    assert state["completed"] is True and state["cancelled"] is False
    assert worker._lease_lost is False
    assert calls["n"] >= 3
    assert any("transient failure" in r.message for r in caplog.records)


def test_worker_explicit_lease_loss_cancels_job_but_does_not_raise(caplog):
    worker, state, job = _lease_worker(renew=lambda: False, sleep=0.5)
    with caplog.at_level(logging.WARNING, logger="partner.runtime.event_worker"):
        asyncio.run(worker._run_with_lease(job))  # must not propagate CancelledError
    assert worker._lease_lost is True
    assert state["cancelled"] is True and state["completed"] is False
    assert any("lease lost" in r.message for r in caplog.records)
    assert any("worker slot continues" in r.message for r in caplog.records)


def test_worker_transient_loss_past_safe_window_cancels():
    def always_fail():
        raise OSError("disk io error")

    worker, state, job = _lease_worker(
        renew=always_fail, sleep=0.6,
        heartbeat_db_extend_seconds=0.08, heartbeat_safety_margin_seconds=0.02,
    )
    asyncio.run(worker._run_with_lease(job))
    assert worker._lease_lost is True
    assert state["cancelled"] is True
    assert state["completed"] is False


def test_scheduler_renew_rejected_logs_diagnostics_and_loses():
    worker = SimpleNamespace()
    worker.scheduler_mode = True
    worker._db_lease_owner = "o"
    worker._db_lease_job_id = "job_s"
    worker._scheduler_lease = SimpleNamespace(root_job_id="job_s", task_id="job_s", worker_id="exec-01-1")
    task = SimpleNamespace(lease_owner="exec-02-9", lease_expiry=123.0, status="running")

    class Scheduler:
        store = SimpleNamespace(load_task_graph=lambda root: SimpleNamespace(get=lambda tid: task))

        def renew(self, lease):
            return False

    worker._task_scheduler = lambda: Scheduler()
    worker._renew_scheduler_lease = MethodType(EventWorker._renew_scheduler_lease, worker)
    with pytest.MonkeyPatch.context() as mp:
        records: list[str] = []
        logger = logging.getLogger("partner.runtime.event_worker")
        handler = logging.Handler()
        handler.emit = lambda record: records.append(record.getMessage())  # type: ignore[method-assign]
        logger.addHandler(handler)
        try:
            assert worker._renew_scheduler_lease() is False
        finally:
            logger.removeHandler(handler)
    assert any("scheduler lease renew rejected" in m for m in records)
    assert any("current_owner=exec-02-9" in m for m in records)


def test_finish_scheduled_job_skips_completion_after_lease_loss(caplog):
    worker = SimpleNamespace()
    worker._lease_lost = True
    worker._scheduler_lease = SimpleNamespace(root_job_id="job_x", task_id="job_x", worker_id="w")
    worker._task_scheduler = lambda: (_ for _ in ()).throw(AssertionError("must not complete after lease loss"))
    worker._finish_scheduled_job = MethodType(EventWorker._finish_scheduled_job, worker)
    job = SimpleNamespace(job_id="job_x", finished_at="", status="running", flow_id="f", flow_type="computer_use", error="")
    with caplog.at_level(logging.WARNING, logger="partner.runtime.event_worker"):
        worker._finish_scheduled_job(job)
    assert worker._scheduler_lease is None
    assert any("left to lease recovery" in r.message for r in caplog.records)
