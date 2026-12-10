"""Legacy Job run log -> v1 session log migration (v0 -> v1, non-destructive)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from partner.projections.bubble import delivery_text
from partner.session.log import SessionLog
from partner.session.runlog import (JOB_EVENT, legacy_run_log_path, migrate_job,
                                    migrate_workspace, read_job_events,
                                    session_id_for_job)


def _workspace_with_legacy(tmp_path: Path, job_id: str) -> Path:
    path = legacy_run_log_path(tmp_path, job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"at": "2026-12-10T10:00:00+00:00", "job_id": job_id, "kind": "run_intake",
         "request": "你好"},
        {"at": "2026-12-10T10:01:00+00:00", "job_id": job_id,
         "event_type": "delivery.send_text", "phase": "finished", "flow_id": "flow_x",
         "output": {"message": "本轮完成：三条要点已整理。"}},
    ]
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
                    encoding="utf-8")
    return path


def test_migrate_job_is_lossless_idempotent_and_keeps_legacy(tmp_path):
    job_id = "job_abcdef123456"
    legacy = _workspace_with_legacy(tmp_path, job_id)
    before = hashlib.sha256(legacy.read_bytes()).hexdigest()
    session_id = session_id_for_job(job_id)
    assert session_id.startswith("sess_") and len(session_id) <= 32

    first = migrate_job(tmp_path, job_id)
    assert first["migrated"] is True and first["events"] == 2
    assert hashlib.sha256(legacy.read_bytes()).hexdigest() == before  # untouched

    second = migrate_job(tmp_path, job_id)
    assert second["migrated"] is False and second["reason"] == "already_v1"

    log = SessionLog.open(tmp_path, session_id)
    events = log.events()
    assert events[0]["type"] == "session/created"
    job_events = [event for event in events if event["type"] == JOB_EVENT]
    assert len(job_events) == 2
    assert job_events[1]["data"]["event_type"] == "delivery.send_text"

    rows = read_job_events(tmp_path, job_id)
    assert len(rows) == 2
    assert rows[0]["kind"] == "run_intake"


def test_bubble_projection_is_identical_before_and_after_migration(tmp_path):
    job_id = "job_feedface1234"
    _workspace_with_legacy(tmp_path, job_id)
    before = delivery_text(tmp_path, job_id)
    assert before == "本轮完成：三条要点已整理。"
    migrate_job(tmp_path, job_id)
    after = delivery_text(tmp_path, job_id)
    assert after == before


def test_migrate_workspace_bounded(tmp_path):
    for index in range(3):
        _workspace_with_legacy(tmp_path, f"job_{index:012d}")
    result = migrate_workspace(tmp_path, limit=2)
    assert result["scanned"] == 2
    assert result["migrated"] == 2


def test_no_legacy_is_a_noop(tmp_path):
    result = migrate_job(tmp_path, "job_missing")
    assert result["migrated"] is False and result["reason"] == "no_legacy"
