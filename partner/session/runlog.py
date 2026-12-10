"""Migrate legacy Job run logs into the v1 session log (v0 -> v1, adjacent only).

v0 layout: ``state/run_logs/<job_id>/events.jsonl`` — one mixed-schema row per
line (``at``/``kind``/``event_type``/``output`` ...), written by the old
EventRunLog projection.  v1 is the session log: ``sessions/<session_id>/
session.v1.jsonl`` with header + ``v/seq/ts/session_id/type/data``.

Rules:
- one deterministic session per Job (``sess_`` + sanitized job id), so a Job's
  whole archive is one append-only session;
- each legacy row becomes one ``job/event`` event whose ``data`` keeps the
  original fields (lossless, so bubble projections stay byte-for-byte equal);
- already-migrated Jobs are not re-migrated; a Job with no legacy log is a no-op;
- legacy files are never rewritten or deleted (historical evidence stays).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List

from .errors import ERR_SESSION_NOT_FOUND, SessionError
from .log import SessionLog

JOB_EVENT = "job/event"


def legacy_run_log_path(workspace: str | Path, job_id: str) -> Path:
    root = Path(workspace).expanduser().resolve()
    if root.parent.name == "instances":
        root = root.parent.parent
    safe = "".join(char for char in str(job_id) if char.isalnum() or char in "_-.")
    return root / "state" / "run_logs" / (safe or "unknown_job") / "events.jsonl"


def session_id_for_job(job_id: str) -> str:
    """Stable, schema-valid session id for a Job (^sess_[a-z0-9]{6,32}$)."""

    compact = re.sub(r"[^a-z0-9]", "", str(job_id or "").lower())[:26]
    compact = compact or "unknown"
    return "sess_" + compact


def _open_or_create(workspace: str | Path, session_id: str, job_id: str) -> SessionLog:
    try:
        return SessionLog.open(workspace, session_id)
    except SessionError as exc:
        if getattr(exc, "code", "") != ERR_SESSION_NOT_FOUND:
            raise
        return SessionLog.create(workspace, title=f"Job {job_id}",
                                 session_id=session_id)


def _legacy_rows(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return rows
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if isinstance(raw, dict):
            rows.append(raw)
    return rows


def _has_job_events(log: SessionLog) -> bool:
    return any(str(event.get("type")) == JOB_EVENT for event in log.events())


def migrate_job(workspace: str | Path, job_id: str) -> Dict[str, Any]:
    """Migrate one Job's legacy run log; idempotent and non-destructive."""

    session_id = session_id_for_job(job_id)
    legacy = legacy_run_log_path(workspace, job_id)
    if not legacy.is_file():
        return {"job_id": job_id, "session_id": session_id, "migrated": False,
                "reason": "no_legacy", "events": 0}
    log = _open_or_create(workspace, session_id, job_id)
    if _has_job_events(log):
        return {"job_id": job_id, "session_id": session_id, "migrated": False,
                "reason": "already_v1", "events": 0}
    migrated = 0
    for raw in _legacy_rows(legacy):
        log.append(JOB_EVENT, raw, actor="worker")
        migrated += 1
    return {"job_id": job_id, "session_id": session_id,
            "migrated": migrated > 0, "reason": "migrated",
            "events": migrated, "legacy": str(legacy)}


def migrate_workspace(workspace: str | Path, *, limit: int = 200) -> Dict[str, Any]:
    """Bounded maintenance migration of legacy Job run logs."""

    root = Path(workspace).expanduser().resolve()
    run_logs = root / "state" / "run_logs"
    if not run_logs.is_dir():
        return {"migrated": 0, "errors": [], "scanned": 0}
    paths = sorted(run_logs.glob("*/events.jsonl"))[:max(0, int(limit))]
    migrated: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for legacy in paths:
        job_id = legacy.parent.name
        try:
            result = migrate_job(root, job_id)
        except Exception as exc:  # noqa: BLE001 - migration is best effort
            errors.append({"job_id": job_id, "error": f"{type(exc).__name__}: {exc}"})
            continue
        if result.get("migrated"):
            migrated.append(result)
    return {"migrated": len(migrated), "errors": errors, "scanned": len(paths)}


def read_job_events(workspace: str | Path, job_id: str) -> List[Dict[str, Any]]:
    """Read a Job's events from the session log, migrating legacy on demand."""

    session_id = session_id_for_job(job_id)
    try:
        log = SessionLog.open(workspace, session_id)
    except SessionError:
        result = migrate_job(workspace, job_id)
        if not result.get("migrated"):
            return []
        log = SessionLog.open(workspace, session_id)
    events: List[Dict[str, Any]] = []
    for event in log.events():
        if str(event.get("type")) != JOB_EVENT:
            continue
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        row = dict(data)
        row.setdefault("seq", event.get("seq"))
        row.setdefault("at", event.get("ts"))
        events.append(row)
    return events


__all__ = ["JOB_EVENT", "legacy_run_log_path", "migrate_job", "migrate_workspace",
           "read_job_events", "session_id_for_job"]
