"""Bubble projection: project a Job's log/record into user-visible assistant text.

This is a pure read layer: the web console, usage archive and RSI readers must
not each re-implement "what did the assistant finally say".  Legacy behavior is
preserved exactly (delivery.send_text events, summary markdown, RUN_LOG tail).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List

from partner.session.runlog import legacy_run_log_path, read_job_events

TERMINAL_STATUSES = {"completed", "failed", "cancelled", "blocked"}
STATUS_LABELS = {
    "queued": "排队中",
    "dispatched": "已派发",
    "running": "执行中",
    "paused": "已暂停",
    "blocked": "已阻塞",
}


def legacy_events(workspace: str | Path, job_id: str) -> List[Dict[str, Any]]:
    path = legacy_run_log_path(workspace, job_id)
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    events: List[Dict[str, Any]] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def flatten_event(event: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten a session event back to the legacy reader shape."""

    payload = event.get("data") if isinstance(event.get("data"), dict) else {}
    row = dict(payload)
    row.setdefault("seq", event.get("seq"))
    row.setdefault("at", event.get("ts"))
    return row


def all_events(workspace: str | Path, job_id: str) -> List[Dict[str, Any]]:
    """Session-log events (migrated on demand); legacy rows as a safe fallback."""

    try:
        migrated = read_job_events(workspace, job_id)
    except Exception:  # noqa: BLE001 - a broken log must not break the bubble
        migrated = []
    if migrated:
        return migrated
    return legacy_events(workspace, job_id)


def _delivery_from_rows(rows: List[Dict[str, Any]]) -> str:
    for row in reversed(rows):
        event_type = str(row.get("event_type") or "").strip()
        if event_type != "delivery.send_text":
            continue
        if str(row.get("phase") or "") != "finished":
            continue
        if str(row.get("flow_id") or "").startswith("notify_"):
            continue
        output = row.get("output")
        if not isinstance(output, dict):
            continue
        message = str(output.get("message") or output.get("text") or "").strip()
        if message:
            return message
    return ""


def delivery_text(workspace: str | Path, job_id: str) -> str:
    """Last real delivery message recorded in the Job's log.

    The session log is authoritative when complete, but older/partial migrations
    can contain only lifecycle events; in that case read the legacy run log too,
    otherwise the bubble falls back to a machine artifact summary.
    """

    text = _delivery_from_rows(all_events(workspace, job_id))
    if text:
        return text
    return _delivery_from_rows(legacy_events(workspace, job_id))


def _run_log_dir(workspace: str | Path, job_id: str) -> Path:
    root = Path(workspace).expanduser().resolve()
    if root.parent.name == "instances":
        root = root.parent.parent
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(job_id or ""))
    return root / "state" / "run_logs" / safe


def summary_text(workspace: str | Path, job_id: str) -> str:
    directory = _run_log_dir(workspace, job_id)
    try:
        candidates = [p for p in directory.glob("*SUMMARY.md") if "notify" not in p.name]
    except OSError:
        return ""
    candidates.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if text:
            return text[-4000:]
    return ""


def run_log_tail(workspace: str | Path, job_id: str) -> str:
    path = _run_log_dir(workspace, job_id) / "RUN_LOG.md"
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    return text[-4000:]


def assistant_text(workspace: str | Path, record: Dict[str, Any]) -> str:
    status = str(record.get("status") or "")
    job_id = str(record.get("job_id") or "")
    if status not in TERMINAL_STATUSES:
        label = STATUS_LABELS.get(status) or (status or "处理中")
        event_id = str(record.get("current_event_id") or "")
        suffix = f"（当前事件 {event_id}）" if event_id else ""
        return f"任务{label}{suffix}，完成后这里会显示最终回复。"
    if status in {"failed", "cancelled", "blocked"}:
        error = str(record.get("error") or "").strip()
        prefix = {"failed": "任务执行失败", "cancelled": "任务已取消",
                  "blocked": "任务受阻"}.get(status, f"任务状态 {status}")
        return f"{prefix}：{error}" if error else f"{prefix}。"
    return (delivery_text(workspace, job_id)
            or summary_text(workspace, job_id)
            or run_log_tail(workspace, job_id)
            or "任务已完成；本次运行没有记录可见的文字交付。")


__all__ = ["all_events", "assistant_text", "delivery_text", "flatten_event",
           "legacy_events", "run_log_tail", "summary_text"]
