"""Static tests for the new request_id idempotency layer (M1).

Tests the ``submit_idempotent`` and ``lookup_by_request_id`` methods
on ``JobRepository``.  Uses the real ``init(repo_root)`` factory with
a temporary directory so the test is end-to-end with the real SQLite
schema.
"""
from __future__ import annotations

import sqlite3

import pytest


@pytest.fixture
def repo(tmp_path):
    from partner.index.job_repository import init
    return init(tmp_path)


def _payload(request_id="req-1", fingerprint="sha256:abc"):
    return {
        "request_id": request_id,
        "request_fingerprint": fingerprint,
        "project_id": "molecular_generation",
        "request": "test message",
        "title": "t",
        "channel": "web",
        "sender_id": "web:test",
        "sender_name": "WebUser",
        "persona_hint": "02",
        "metadata": {"k": "v"},
    }


def test_first_submission_inserts(repo):
    row = repo.submit_idempotent(**_payload())
    assert row["status"] == "queued"
    assert row["request_id"] == "req-1"
    assert row["request_fingerprint"].startswith("sha256:")


def test_replay_same_fingerprint_returns_same_row(repo):
    a = repo.submit_idempotent(**_payload(request_id="req-2", fingerprint="sha256:abc"))
    b = repo.submit_idempotent(**_payload(request_id="req-2", fingerprint="sha256:abc"))
    assert a["job_id"] == b["job_id"]


def test_different_fingerprint_raises_idempotency_conflict(repo):
    repo.submit_idempotent(**_payload(request_id="req-3", fingerprint="sha256:aaa"))
    with pytest.raises(RuntimeError, match="idempotency_conflict"):
        repo.submit_idempotent(**_payload(request_id="req-3", fingerprint="sha256:bbb"))


def test_lookup_by_request_id_returns_row(repo):
    inserted = repo.submit_idempotent(**_payload(request_id="req-4"))
    found = repo.lookup_by_request_id("req-4")
    assert found is not None
    assert found["job_id"] == inserted["job_id"]


def test_no_request_id_falls_back_to_plain_submit(repo):
    payload = _payload(request_id="")
    payload.pop("request_fingerprint")
    row = repo.submit_idempotent(**payload)
    assert row["status"] == "queued"
    assert row.get("request_id") in (None, "")


def test_unique_index_rejects_race(repo):
    # Two concurrent inserts with the same request_id but the
    # fingerprint is identical.  The unique index prevents a
    # double insert; the second one must raise.
    import sqlite3 as _sq
    # Insert first
    repo.submit_idempotent(**_payload(request_id="req-race", fingerprint="sha256:zzz"))
    # Manually try to insert a second row bypassing submit_idempotent
    # to simulate a race.
    repo._ensure_schema()
    conn = _sq.connect(repo.db_path)
    with pytest.raises(_sq.IntegrityError):
        conn.execute(
            "INSERT INTO jobs (job_id, project_id, request, status, request_id, request_fingerprint) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("job_fake", "molecular_generation", "x", "queued", "req-race", "sha256:zzz"),
        )

# ---------------------------------------------------------------------------
# Sprint 37 (2026-09-18): schedule() must never revive a cancelled or terminal
# job.  claim_next filters cancel_requested = 0, so rewriting a cancelled row to
# 'queued' either strands it or -- once the flag is cleared -- silently
# re-dispatches cancelled work.
# ---------------------------------------------------------------------------


def test_schedule_reschedules_a_live_job(repo):
    row = repo.submit_idempotent(**_payload(request_id="req-sched-live"))
    assert repo.schedule(row["job_id"], next_run_at=1.0) is True
    assert repo.get(row["job_id"])["status"] == "queued"


def test_schedule_refuses_cancelled_job(repo):
    row = repo.submit_idempotent(**_payload(request_id="req-sched-cancel"))
    assert repo.request_cancel(row["job_id"], actor="test") is True
    assert repo.schedule(row["job_id"], next_run_at=1.0) is False
    after = repo.get(row["job_id"])
    assert after["status"] == "cancelled"
    assert after["cancel_requested"] == 1
    # cancelled work must not be claimable either
    assert repo.claim_next(owner="w1", statuses=("queued", "dispatched", "running")) is None


def test_schedule_refuses_terminal_job(repo):
    row = repo.submit_idempotent(**_payload(request_id="req-sched-done"))
    claimed = repo.claim_next(owner="w1", statuses=("queued",))
    assert claimed is not None and claimed["job_id"] == row["job_id"]
    assert repo.finalize(row["job_id"], owner="w1",
                         fencing_token=claimed["fencing_token"],
                         final_status="completed") is True
    assert repo.schedule(row["job_id"], next_run_at=1.0) is False
    assert repo.get(row["job_id"])["status"] == "completed"
