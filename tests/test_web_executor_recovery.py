"""Regression: a web console restart must not leave jobs stuck in ``running``.

The single-process console runs EventFlow workers in-process.  When the
process exits, whatever a worker was executing stays ``running`` in the shared
SQLite queue with a lease nobody renews, and workers only claim ``queued``
rows, so the console would show a job that never finishes.  Startup recovery
must finalize those rows as ``failed`` with an explicit reason.
"""
from __future__ import annotations

from pathlib import Path

from partner.index.job_repository import init as init_jobs
from partner.index.sqlite_base import get_connection
from partner.web.executor import STALE_RUNNING_ERROR, recover_orphaned_jobs


def _mark_running(workspace: Path, job_id: str) -> None:
    repo = init_jobs(workspace)
    conn = get_connection(repo.db_path)
    conn.execute(
        "UPDATE jobs SET status='running', lease_owner='shared-0', "
        "lease_expiry=0, current_event_id='promote' WHERE job_id=?",
        (job_id,),
    )
    conn.commit()


def test_recover_orphaned_running_jobs(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    repo = init_jobs(workspace)
    job_id = repo.submit(project_id="proj", request="hello", channel="web")
    _mark_running(workspace, job_id)

    recovered = recover_orphaned_jobs(workspace)

    assert recovered == 1
    record = init_jobs(workspace).get(job_id)
    assert record["status"] == "failed"
    assert record["error"] == STALE_RUNNING_ERROR
    assert record["finished_at"]
    assert record["lease_owner"] is None


def test_recover_is_a_noop_when_nothing_is_orphaned(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    repo = init_jobs(workspace)
    job_id = repo.submit(project_id="proj", request="hello", channel="web")

    assert recover_orphaned_jobs(workspace) == 0
    assert init_jobs(workspace).get(job_id)["status"] == "queued"


def _mark_running_lease(workspace: Path, job_id: str, *, expiry: float) -> None:
    repo = init_jobs(workspace)
    conn = get_connection(repo.db_path)
    conn.execute(
        "UPDATE jobs SET status='running', lease_owner='shared-live', "
        "lease_expiry=?, current_event_id='promote' WHERE job_id=?",
        (expiry, job_id),
    )
    conn.commit()


def test_periodic_recovery_ignores_live_lease_and_handles_expired(tmp_path):
    import time
    from partner.web.executor import run_stale_recovery_once

    workspace = tmp_path / "ws"
    workspace.mkdir()
    repo = init_jobs(workspace)
    live = repo.submit(project_id="proj", request="live", channel="web")
    dead = repo.submit(project_id="proj", request="dead", channel="web")
    _mark_running_lease(workspace, live, expiry=time.time() + 600)
    _mark_running_lease(workspace, dead, expiry=time.time() - 600)

    result = run_stale_recovery_once(workspace)

    assert result["jobs"] == 1
    assert init_jobs(workspace).get(live)["status"] == "running"
    assert init_jobs(workspace).get(live)["lease_owner"] == "shared-live"
    assert init_jobs(workspace).get(dead)["status"] == "failed"
    assert init_jobs(workspace).get(dead)["error"] == STALE_RUNNING_ERROR


def test_stale_recovery_thread_runs_periodically(tmp_path, monkeypatch):
    import threading
    import time
    from partner.web import executor as executor_module

    calls = []
    monkeypatch.setattr(executor_module, "run_stale_recovery_once",
                        lambda workspace: calls.append(workspace) or {"jobs": 0, "turns": {}})
    stop = threading.Event()
    thread = executor_module.start_stale_recovery_thread(
        tmp_path, interval_seconds=1.0, stop_event=stop)
    time.sleep(1.25)
    stop.set()
    thread.join(timeout=2)
    assert calls
    assert not thread.is_alive()


def test_recovered_jobs_also_align_conversation_bubbles(tmp_path, monkeypatch):
    from partner.web import executor as executor_module
    from partner.web import turn as turn_module

    aligned = []
    monkeypatch.setattr(executor_module, "recover_stale_jobs", lambda workspace: 2)
    monkeypatch.setattr(turn_module, "recover_interrupted_turns",
                        lambda workspace: aligned.append(workspace) or {"finalized": 2})
    result = executor_module.run_stale_recovery_once(tmp_path)
    assert result["jobs"] == 2
    assert aligned and result["turns"]["finalized"] == 2
