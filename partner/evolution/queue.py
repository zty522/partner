"""Single-process self-evolution request queue.

All self-evolution work is serialized through this queue: user requests from the
console and auto-detected requests are records here; exactly one self-improvement
Job may run at a time.  A dedicated queue worker process calls ``tick``.
"""
from __future__ import annotations

import fcntl
import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

QUEUE_REL = Path("state") / "evolution" / "queue.json"
_ACTIVE_JOB_STATUSES = {"queued", "dispatched", "running", "checkpointed"}
_EVOLUTION_FLOWS = {"self_improvement_cycle", "self_evolution", "autonomous_evolution",
                     "autonomous_evolution_attempt"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / QUEUE_REL


def _load(workspace: str | Path) -> Dict[str, Any]:
    try:
        data = json.loads(_path(workspace).read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("entries"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"schema_version": 1, "entries": []}


def _save(workspace: str | Path, data: Dict[str, Any]) -> None:
    path = _path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _job(workspace: Path, job_id: str) -> dict:
    try:
        return json.loads((workspace / "state" / "application" / "jobs" /
                           f"{job_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _flow(workspace: Path, job: dict) -> dict:
    flow_id = str(job.get("flow_id") or "")
    if not flow_id:
        return {}
    try:
        return json.loads((workspace / "state" / "event_flows" /
                           f"{flow_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def active_job(workspace: str | Path) -> str:
    workspace = Path(workspace).expanduser().resolve()
    directory = workspace / "state" / "application" / "jobs"
    rows = []
    for path in directory.glob("job_*.json"):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if str(row.get("flow_type") or "") not in _EVOLUTION_FLOWS:
            continue
        if str(row.get("status") or "") in _ACTIVE_JOB_STATUSES:
            rows.append(row)
    if not rows:
        return ""
    priority = {"running": 0, "checkpointed": 1, "dispatched": 2, "queued": 3}
    rows.sort(key=lambda row: (priority.get(str(row.get("status") or ""), 9),
                               str(row.get("created_at") or "")), reverse=False)
    return str(rows[0].get("job_id") or "")


def _summary_and_effective(workspace: Path, job: dict) -> tuple[str, bool, str]:
    """Return (summary, production_effective, state) from execution receipts.

    Never trust the model-authored narrative for user-visible outcome claims;
    only production_effective=true may be described as 已落地.
    """

    from partner.evolution.receipts import load_evolution_receipt, summary_from_receipt

    receipt = load_evolution_receipt(workspace, str(job.get("job_id") or ""))
    state = str(receipt.get("state") or "inconclusive")
    production = bool(receipt.get("production_effective"))
    return summary_from_receipt(receipt)[:1200], production, state


def _notify_conversation(workspace: Path, entry: dict, outcome: str,
                          summary: str, production: bool, state: str = "") -> None:
    conversation_id = str(entry.get("conversation_id") or "")
    if not conversation_id:
        return
    try:
        outcome_label = "已完成" if outcome == "done" else "未完成"
        text = f"自进化任务{outcome_label}。" + (f"{summary}\n" if summary else "")
        if state == "applied" and production:
            text += "改动已通过隔离验证并落地生产。"
        else:
            text += "这次没有形成可落地的改动，详情可在自进化面板查看。"
        folder = workspace / "state" / "evolution" / "notifications"
        folder.mkdir(parents=True, exist_ok=True)
        payload = {"conversation_id": conversation_id, "text": text,
                   "queue_id": entry.get("id"), "job_id": entry.get("job_id") or "",
                   "production_effective": bool(production),
                   "execution_state": state or ("applied" if production else "no_attempt")}
        (folder / f"{entry.get('id') or uuid.uuid4().hex}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001 - notification must not break the queue
        pass


def _submit(workspace: Path, entry: dict) -> Dict[str, Any]:
    try:
        from partner.kernel.ports import submit_self_improvement

        user_request = bool(entry.get("apply"))
        result = submit_self_improvement()(
            workspace_root=str(workspace), text=str(entry.get("text") or ""),
            channel="web", sender_id="web:local-operator:01",
            sender_name="本机管理员", persona_hint="01",
            project_id="agent_self_evolution", mode="self_improvement", scope="",
            execution_constraints={"evolution_cycle": True,
                                   "evolution_apply": bool(user_request)},
            report_policy="none",
            intent_contract={
                "workstream_type": "self_improvement",
                "original_request": str(entry.get("text") or ""),
                "profile": "deep",
                "queue_id": str(entry.get("id") or ""),
                "origin": "user_panel" if user_request else "auto_detected",
                "execution_constraints": {"evolution_cycle": True,
                                          "evolution_apply": bool(user_request)},
            },
        )
        return {"submitted": bool(result.job_id), "job_id": result.job_id,
                "status": result.status, "route": result.route}
    except Exception as exc:  # noqa: BLE001 - queue reports, never crashes
        return {"submitted": False, "error": f"{type(exc).__name__}: {exc}"}


def enqueue(workspace: str | Path, text: str, *, origin: str = "user",
            apply: bool | None = None,
            metadata: Dict[str, Any] | None = None) -> Dict[str, Any]:
    workspace = Path(workspace).expanduser().resolve()
    clean = str(text or "").strip()
    if not clean:
        return {"ok": False, "error": "empty request"}
    data = _load(workspace)
    entries: List[dict] = list(data.get("entries") or [])
    meta = dict(metadata or {})
    entry = {"id": uuid.uuid4().hex, "at": _now(), "text": clean[:4000],
             "origin": "auto" if origin == "auto" else "user",
             "apply": bool(origin == "user" if apply is None else apply),
             "conversation_id": str(meta.get("conversation_id") or ""),
             "message_id": str(meta.get("message_id") or ""),
             "status": "queued", "job_id": "", "summary": "",
             "production_effective": False}
    entries.append(entry)
    data["entries"] = entries[-200:]
    _save(workspace, data)
    tick(workspace)
    data = _load(workspace)
    current = next((row for row in data.get("entries") or []
                    if row.get("id") == entry["id"]), entry)
    pending = [row for row in data.get("entries") or [] if row.get("status") == "queued"]
    return {"ok": True, "queued": True, "entry": current,
            "started": current.get("status") == "running",
            "position": len(pending)}


@contextmanager
def _locked(workspace: Path):
    path = workspace / "state" / "evolution" / "queue.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def tick(workspace: str | Path) -> Dict[str, Any]:
    workspace = Path(workspace).expanduser().resolve()
    with _locked(workspace):
        return _tick_unlocked(workspace)


def _tick_unlocked(workspace: Path) -> Dict[str, Any]:
    """Finalize the running entry and start the next queued one, if idle."""
    data = _load(workspace)
    entries: List[dict] = list(data.get("entries") or [])
    changed = False
    active = active_job(workspace)
    for entry in entries:
        if entry.get("status") != "running" or not entry.get("job_id"):
            continue
        job = _job(workspace, str(entry["job_id"]))
        status = str(job.get("status") or "")
        if status in _ACTIVE_JOB_STATUSES or not status:
            continue
        # A root Job can complete while its self_evolution child is still active;
        # keep the queue entry running until the whole lineage is idle.
        if active:
            continue
        summary, production, execution_state = _summary_and_effective(workspace, job)
        entry["status"] = "done" if status == "completed" else "failed"
        entry["summary"] = summary
        entry["production_effective"] = production
        entry["execution_state"] = execution_state
        entry["finished_at"] = str(job.get("finished_at") or job.get("updated_at") or _now())
        _notify_conversation(workspace, entry, entry["status"], summary, production,
                             execution_state)
        changed = True
    active = active_job(workspace)
    has_running_entry = any(row.get("status") == "running" for row in entries)
    if not active and not has_running_entry:
        queued = next((row for row in entries if row.get("status") == "queued"), None)
        if queued is not None:
            submitted = _submit(workspace, queued)
            if submitted.get("submitted"):
                queued["status"] = "running"
                queued["job_id"] = submitted["job_id"]
                queued["started_at"] = _now()
            else:
                queued["status"] = "failed"
                queued["summary"] = str(submitted.get("error") or submitted.get("reason") or "提交失败")
                queued["execution_state"] = "no_attempt"
                queued["finished_at"] = _now()
                _notify_conversation(workspace, queued, "未完成", queued["summary"], False,
                                     "no_attempt")
            changed = True
    if changed:
        data["entries"] = entries[-200:]
        _save(workspace, data)
    pending = [row for row in entries if row.get("status") == "queued"]
    running = next((row for row in entries if row.get("status") == "running"), None)
    return {"active_job": active, "running": running, "pending": pending}


def conversation_entries(workspace: str | Path, conversation_id: str) -> list[dict]:
    """Read only the queue ledger when projecting one chat."""
    return [row for row in _load(workspace).get("entries", [])
            if row.get("conversation_id") == conversation_id]


def conversation_statuses(workspace: str | Path) -> Dict[str, Dict[str, Any]]:
    """Cheap per-conversation queue projection; reads queue.json only.

    No Job/Flow scan: queue entries already carry lifecycle status, so sidebar
    polling can call this once per conversation page without reading 100 jobs.
    """

    data = _load(workspace)
    result: Dict[str, Dict[str, Any]] = {}
    active_priority = {"running": 3, "queued": 2, "done": 1, "failed": 1}
    for entry in data.get("entries") or []:
        conversation_id = str(entry.get("conversation_id") or "")
        if not conversation_id:
            continue
        candidate = {
            "status": str(entry.get("status") or "queued"),
            "origin": str(entry.get("origin") or "auto"),
            "queue_id": str(entry.get("id") or ""),
            "summary": str(entry.get("summary") or ""),
            "production_effective": bool(entry.get("production_effective")),
            "at": str(entry.get("finished_at") or entry.get("started_at") or entry.get("at") or ""),
        }
        old = result.get(conversation_id)
        if old is None:
            result[conversation_id] = candidate
            continue
        old_priority = active_priority.get(str(old.get("status")), 0)
        new_priority = active_priority.get(candidate["status"], 0)
        if new_priority >= old_priority:
            result[conversation_id] = candidate
    return result


def snapshot(workspace: str | Path, *, limit: int = 50) -> Dict[str, Any]:
    workspace = Path(workspace).expanduser().resolve()
    data = _load(workspace)
    entries = list(data.get("entries") or [])
    pending = [row for row in entries if row.get("status") == "queued"]
    running = next((row for row in entries if row.get("status") == "running"), None)
    return {
        "running": running,
        "pending": [{"id": row.get("id"), "at": row.get("at"), "text": row.get("text"),
                     "origin": row.get("origin")} for row in pending],
        "entries": entries[-max(1, int(limit)):],
        "active_job": active_job(workspace),
    }


__all__ = ["QUEUE_REL", "active_job", "enqueue", "snapshot", "tick"]
