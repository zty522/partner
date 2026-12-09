"""Read-only job views for the web console (job list + chat-style messages).

``GET /api/jobs`` projects the full indexed job records (the older version
returned a cut-down column list that had no ``mode``/``request``).
``GET /api/jobs/<job_id>/messages`` turns one Job into the two-message
conversation the web UI renders: the original request, plus the final
assistant delivery once the Job is terminal (falling back to the flow
summary / run log when no delivery text was recorded).

Authorization matches the rest of the API: the session subject must exist
and the Job must belong to one of its allowed instances.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

try:
    from flask import jsonify, abort, request, session, current_app
    _HAVE_FLASK = True
except Exception:  # pragma: no cover - the web dependency is always present in prod
    _HAVE_FLASK = False

TERMINAL_STATUSES = {"completed", "failed", "cancelled", "blocked"}
_STATUS_LABELS = {
    "queued": "排队中",
    "dispatched": "已派发",
    "running": "执行中",
    "paused": "已暂停",
    "blocked": "已阻塞",
}


def _workspace() -> Path:
    return Path(session.get("workspace") or current_app.config.get("PARTNER_WORKSPACE")
                or "~/partner_workspace")


def _subject() -> dict:
    sub = session.get("subject") or {}
    if not sub:
        abort(401, description="not authenticated")
    return sub


def _authorised_record(workspace: Path, job_id: str) -> dict:
    sub = _subject()
    from partner.index.job_repository import init as _init_repo
    record = _init_repo(workspace).get_record(job_id)
    if not record:
        abort(404, description="job not found")
    allowed = {str(value) for value in sub.get("allowed_instances") or []}
    assigned = str(record.get("assigned_instance") or record.get("origin_instance") or "")
    if assigned and assigned not in allowed:
        abort(403, description="job belongs to an unauthorised instance")
    return record


# ---------------------------------------------------------------------------
# job list projection
# ---------------------------------------------------------------------------
def _job_mode(record: dict) -> str:
    contract = record.get("intent_contract")
    mode = ""
    if isinstance(contract, dict):
        mode = str(contract.get("mode") or "")
    return mode or str(record.get("mode") or record.get("route") or record.get("flow_type") or "")


def project_job(record: dict) -> dict:
    return {
        "job_id": str(record.get("job_id") or ""),
        "status": str(record.get("status") or ""),
        "mode": _job_mode(record),
        "project_id": str(record.get("project_id") or ""),
        "title": str(record.get("title") or ""),
        "created_at": str(record.get("created_at") or ""),
        "updated_at": str(record.get("updated_at") or ""),
        "current_event_id": str(record.get("current_event_id") or ""),
        "request": str(record.get("request") or ""),
        "assigned_instance": str(record.get("assigned_instance") or ""),
        "origin_instance": str(record.get("origin_instance") or ""),
        "error": str(record.get("error") or ""),
    }


def _list_records(workspace: Path, limit: int) -> list[dict]:
    from partner.index.resource_catalog import job_records
    rows = job_records(workspace, limit=limit)
    return [row for row in rows if isinstance(row, dict)]


# ---------------------------------------------------------------------------
# assistant-side text for a Job
# ---------------------------------------------------------------------------
def _run_log_dir(workspace: Path, job_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(job_id or ""))
    root = Path(workspace)
    if root.name == "instances":
        root = root.parent.parent
    return root / "state" / "run_logs" / safe


def _delivery_text(workspace: Path, job_id: str) -> str:
    """Last real delivery message recorded in ``events.jsonl``.

    Lifecycle acknowledgement flows (``flow_id`` starting with ``notify_``)
    also emit ``delivery.send_text``; those are receipts, not the answer, so
    they are skipped.
    """
    path = _run_log_dir(workspace, job_id) / "events.jsonl"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        line = line.strip()
        if not line or "delivery.send_text" not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if str(event.get("event_type") or "") != "delivery.send_text":
            continue
        if str(event.get("phase") or "") != "finished":
            continue
        if str(event.get("flow_id") or "").startswith("notify_"):
            continue
        output = event.get("output")
        if not isinstance(output, dict):
            continue
        message = str(output.get("message") or output.get("text") or "").strip()
        if message:
            return message
    return ""


def _summary_text(workspace: Path, job_id: str) -> str:
    directory = _run_log_dir(workspace, job_id)
    try:
        candidates = [p for p in directory.glob("*SUMMARY.md")
                      if "notify" not in p.name]
    except OSError:
        return ""
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if text:
            return text[-4000:]
    return ""


def _run_log_tail(workspace: Path, job_id: str) -> str:
    path = _run_log_dir(workspace, job_id) / "RUN_LOG.md"
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    return text[-4000:]


def job_assistant_text(workspace: Path, record: dict) -> str:
    status = str(record.get("status") or "")
    job_id = str(record.get("job_id") or "")
    if status not in TERMINAL_STATUSES:
        label = _STATUS_LABELS.get(status) or (status or "处理中")
        event_id = str(record.get("current_event_id") or "")
        suffix = f"（当前事件 {event_id}）" if event_id else ""
        return f"任务{label}{suffix}，完成后这里会显示最终回复。"
    if status in {"failed", "cancelled", "blocked"}:
        error = str(record.get("error") or "").strip()
        prefix = {"failed": "任务执行失败", "cancelled": "任务已取消",
                  "blocked": "任务受阻"}.get(status, f"任务状态 {status}")
        return f"{prefix}：{error}" if error else f"{prefix}。"
    return (_delivery_text(workspace, job_id)
            or _summary_text(workspace, job_id)
            or _run_log_tail(workspace, job_id)
            or "任务已完成；本次运行没有记录可见的文字交付。")


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------
def _task_graph_projection(workspace: Path, job_id: str) -> dict:
    """Small read-only projection of the Job's durable task graph (P3).

    The Job record stays the execution contract; this summary lets the console
    show the same DAG the scheduler/task view sees without a second request.
    """

    try:
        from partner.orchestration.task_store import JsonTaskStore

        graph = JsonTaskStore(workspace).load_task_graph(job_id)
        if graph is None:
            return {}
        return {
            "graph_id": graph.graph_id,
            "rollup": graph.rollup_status(),
            "tasks": [
                {"task_id": task.task_id, "kind": task.kind, "status": task.status,
                 "projection": (task.metadata or {}).get("projection", ""),
                 "depends_on": list(task.depends_on), "error": task.error}
                for task in graph.tasks.values()
            ],
        }
    except Exception:  # noqa: BLE001 - the view must never fail on bookkeeping
        return {}


def register_job_views(app: Any) -> None:
    if not _HAVE_FLASK:
        return

    @app.get("/api/jobs")
    def list_jobs():
        sub = _subject()
        ws = _workspace()
        try:
            limit = max(1, min(int(request.args.get("limit", 50)), 500))
        except (TypeError, ValueError):
            limit = 50
        status = str(request.args.get("status") or "")
        try:
            records = _list_records(ws, max(limit, 100))
        except Exception as exc:  # noqa: BLE001 - index unavailable must not 500
            return jsonify({"error": f"job index unavailable: {exc}", "jobs": []}), 503
        allowed = {str(value) for value in sub.get("allowed_instances") or []}
        project_id = str(request.args.get("project_id") or "")
        instance_id = str(request.args.get("instance_id") or "")
        if instance_id and instance_id not in allowed:
            abort(403, description="instance not allowed")
        jobs = []
        for record in records:
            assigned = str(record.get("assigned_instance") or record.get("origin_instance") or "")
            if assigned and assigned not in allowed:
                continue
            if project_id and str(record.get("project_id") or "") != project_id:
                continue
            if instance_id and assigned != instance_id:
                continue
            if status and str(record.get("status") or "") != status:
                continue
            jobs.append(project_job(record))
        jobs.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
        return jsonify({"jobs": jobs[:limit]})

    @app.get("/api/jobs/<job_id>/messages")
    def job_messages(job_id: str):
        ws = _workspace()
        record = _authorised_record(ws, job_id)
        request_text = str(record.get("request") or "")
        messages = [{"role": "user", "text": request_text}]
        messages.append({"role": "assistant", "text": job_assistant_text(ws, record)})
        return jsonify({
            "job_id": job_id,
            "status": str(record.get("status") or ""),
            "messages": messages,
            "task_graph": _task_graph_projection(ws, job_id),
        })
