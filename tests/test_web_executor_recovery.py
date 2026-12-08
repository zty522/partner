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
