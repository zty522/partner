"""Auto-routed turns + work result bubbles for the single-page web console.

One user message in the chat page is answered directly when it is a question
(``chat``) or promoted into a bounded work job when it needs multi-step
execution (``work``).  The decision is made by the chat model itself via
``partner.web.chat``'s router marker; this module only wires the pieces:

* ``POST /api/turn`` accepts one message (callback installed into
  ``partner.web.chat``; the reply thread runs the router and, on
  ``WORK_REQUIRED``, starts a work job here).
* a daemon monitor rewrites the assistant bubble with the real result summary
  plus artifact download links, so the chat page is self-sufficient.
* ``GET /api/models`` lists the models configured in ``config/api.json`` so the
  UI can offer a model picker now and grow later without frontend changes.
* ``GET /api/work/<job_id>/result`` exposes the summary + artifacts.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from flask import abort, jsonify, request

logger = logging.getLogger("partner.web.turn")

TERMINAL_STATUSES = {"completed", "failed", "cancelled", "blocked", "expired"}
SUMMARY_ARTIFACT_KINDS = ("result_summary", "report_markdown")
# Which artifact kinds belong in the chat bubble, most useful first.
ARTIFACT_PRIORITY = {
    "report_pdf": 0,
    "report_markdown": 1,
    "result_summary": 2,
    "run_summary": 3,
    "figure": 4,
    "image": 4,
    "chart": 4,
    "table": 5,
}
# Work outputs are written by the flow into the job working directory.  The
# artifact index only tracks runtime JSON receipts by default, so the console
# registers the deliverables on demand (idempotent) to give the bubble real
# download links instead of "本次运行没有登记产物".
WORK_OUTPUT_KINDS = {
    ".pdf": "report_pdf",
    ".md": "report_markdown",
    ".json": "result_summary",
    ".csv": "table",
    ".tsv": "table",
    ".png": "figure",
    ".jpg": "figure",
    ".jpeg": "figure",
    ".gif": "figure",
    ".svg": "figure",
    ".txt": "run_summary",
}
_WORK_SYSTEM_NAMES = {
    "execution_contract.json",
    "input_consumption.json",
    "verified_project_artifacts.json",
    "events.jsonl",
    "manifest.json",
    "snapshot.json",
    "reply_reconciliation.json",
    "bet.json",
}
_WORK_SYSTEM_PREFIXES = (
    "base_bet", "stl_bet", "rcpt_bet", "exp_bet", "experiment_",
    "job_terminal_state", "token_ledger",
)
LOCAL_SUBJECT = {
    "subject_id": "local-operator",
    "display_name": "本机管理员",
    "allowed_instances": ["01"],
}

_MONITORS: dict[str, threading.Thread] = {}
_MONITORS_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _workspace() -> Path:
    from partner.web.api import _workspace_root
    return Path(_workspace_root())


def _subject() -> dict:
    from partner.web.api import _resolve_caller_subject
    return _resolve_caller_subject()


def _api_json(workspace: Path) -> dict:
    try:
        return json.loads((workspace / "config" / "api.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def model_catalog(workspace: Path) -> dict:
    """Selectable models from ``config/api.json`` (one row per provider block)."""
    data = _api_json(workspace)
    apis = data.get("apis") or {}
    default_provider = str(data.get("default_provider") or "").strip().lower()
    rows: list[dict[str, Any]] = []
    for name, cfg in apis.items():
        if not isinstance(cfg, dict):
            continue
        model = str(cfg.get("model") or "").strip()
        if not model or not str(cfg.get("api_key") or "").strip():
            continue
        rows.append({
            "id": model,
            "model": model,
            "provider": str(name),
            "label": model,
            "default": str(name).lower() == default_provider,
        })
    rows.sort(key=lambda row: (not row["default"], row["id"]))
    default_model = next((row["model"] for row in rows if row["default"]),
                         rows[0]["model"] if rows else "")
    return {"models": rows, "default": default_model}


def path_for_model(workspace: Path, model: str) -> str | None:
    """Map a model id to a configured provider name; ``""`` = config default."""
    model = str(model or "").strip()
    if not model:
        return ""
    catalog = model_catalog(workspace)
    for row in catalog["models"]:
        if row["model"] == model:
            return "" if row["default"] else row["provider"]
    if catalog["default"] == model:
        return ""
    return None


def _record(workspace: Path, job_id: str) -> dict:
    try:
        from partner.index.job_repository import init as init_repo
        return init_repo(workspace).get_record(job_id) or {}
    except Exception:  # noqa: BLE001 - result rendering must not crash
        logger.exception("turn: failed to read job %s", job_id)
        return {}


def _read_text(workspace: Path, path: str, limit: int = 4000) -> str:
    raw = str(path or "").strip()
    if not raw:
        return ""
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = workspace / raw
    try:
        return candidate.read_text(encoding="utf-8", errors="replace").strip()[:limit]
    except OSError:
        return ""


def _artifact_rows(workspace: Path, job_id: str) -> list[dict]:
    try:
        from partner.index import artifact_repository
        repo = artifact_repository.init(workspace)
        return repo.by_job(job_id) or []
    except Exception:  # noqa: BLE001
        logger.exception("turn: artifact lookup failed for %s", job_id)
        return []


def _public_artifact(row: dict) -> dict:
    artifact_id = str(row.get("artifact_id") or "")
    path = str(row.get("path") or "")
    return {
        "artifact_id": artifact_id,
        "name": Path(path).name,
        "kind": str(row.get("kind") or ""),
        "path": path,
        "size_bytes": int(row.get("byte_size") or 0),
        "download_url": f"/api/artifacts/{artifact_id}/download" if artifact_id else "",
    }


def _bubble_artifacts(rows: list[dict]) -> list[dict]:
    """Only meaningful deliverables in the bubble (skip internal event JSON)."""
    artifacts = [_public_artifact(row) for row in rows]
    ranked = sorted(artifacts, key=lambda item: ARTIFACT_PRIORITY.get(item["kind"], 99))
    return [item for item in ranked if item["kind"] in ARTIFACT_PRIORITY][:10]


def _elapsed_seconds(record: dict) -> float:
    try:
        from datetime import datetime, timezone
        created = str(record.get("created_at") or "")
        finished = str(record.get("finished_at") or record.get("updated_at") or "")
        if not created:
            return 0.0
        start = datetime.fromisoformat(created.replace("Z", "+00:00"))
        end = datetime.fromisoformat(finished.replace("Z", "+00:00")) if finished else datetime.now(timezone.utc)
        return max(0.0, (end - start).total_seconds())
    except (TypeError, ValueError):
        return 0.0


def _format_elapsed(seconds: float) -> str:
    total = int(max(0, seconds))
    if total < 60:
        return f"{total} 秒"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} 分 {secs:02d} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes:02d} 分"


def _clean_flow_summary(text: str) -> str:
    """Reject machine flow dumps; keep human summary markdown only."""
    body = str(text or "").strip()
    if not body:
        return ""
    if body.startswith("# Flow 运行摘要") or "每 Event 一行" in body[:200]:
        return ""
    return body


def _summary_from_artifacts(workspace: Path, rows: list[dict]) -> str:
    for row in rows:
        kind = str(row.get("kind") or "")
        if kind not in SUMMARY_ARTIFACT_KINDS:
            continue
        path = str(row.get("path") or "")
        if "notify" in Path(path).name:
            continue
        text = _clean_flow_summary(_read_text(workspace, path, limit=6000))
        if text:
            return text
    return ""


def _register_work_outputs(workspace: Path, job_id: str) -> int:
    """Register deliverables produced by the job's flow (idempotent)."""
    root = workspace / "state" / "event_runtime" / "work" / job_id
    if not root.exists():
        return 0
    try:
        from partner.index.artifact_repository import init as _init_artifacts
        repo = _init_artifacts(workspace)
    except Exception:  # noqa: BLE001
        logger.exception("cannot open artifact repository for %s", job_id)
        return 0
    registered = 0
    for path in sorted(root.rglob("*")):
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        if any(part.startswith(".") for part in path.parts):
            continue
        kind = WORK_OUTPUT_KINDS.get(path.suffix.lower())
        if not kind:
            continue
        if path.name in _WORK_SYSTEM_NAMES or path.name.startswith(_WORK_SYSTEM_PREFIXES):
            continue
        flow_id = path.parent.name if path.parent.name.startswith("flow_") else ""
        try:
            artifact_id = repo.register_if_new(
                path=str(path), kind=kind, purpose="work_output",
                job_id=job_id, flow_id=flow_id,
            )
        except Exception:  # noqa: BLE001
            logger.exception("cannot register artifact %s", path)
            continue
        if artifact_id:
            registered += 1
    return registered


def work_result(workspace: Path, job_id: str) -> dict:
    """Summary + artifacts for one work job (used by the bubble and the API)."""
    record = _record(workspace, job_id)
    status = str(record.get("status") or "")
    if status in TERMINAL_STATUSES:
        _register_work_outputs(workspace, job_id)
    rows = _artifact_rows(workspace, job_id)
    artifacts = _bubble_artifacts(rows)
    from partner.web import job_views
    summary = job_views._delivery_text(workspace, job_id) or ""
    if not summary:
        summary = _summary_from_artifacts(workspace, rows)
    if not summary and record:
        try:
            summary = job_views.job_assistant_text(workspace, record) or ""
        except Exception:  # noqa: BLE001
            summary = ""
    return {
        "job_id": job_id,
        "status": status,
        "title": str(record.get("title") or ""),
        "request": str(record.get("request") or ""),
        "error": str(record.get("error") or ""),
        "current_event_id": str(record.get("current_event_id") or ""),
        "elapsed_seconds": round(_elapsed_seconds(record), 1),
        "summary": str(summary or "")[:2000],
        "artifacts": artifacts,
    }


def compose_work_text(result: dict) -> str:
    """Render the assistant bubble text for a finished work job."""
    status = str(result.get("status") or "")
    elapsed = _format_elapsed(float(result.get("elapsed_seconds") or 0.0))
    if status == "completed":
        header = f"工作已完成（用时 {elapsed}）"
    elif status in {"failed", "blocked"}:
        header = f"工作失败（用时 {elapsed}）"
    elif status == "cancelled":
        header = f"工作已取消（用时 {elapsed}）"
    else:
        header = f"工作正在执行（当前事件：{result.get('current_event_id') or '—'}）"
    body = str(result.get("summary") or "").strip()
    if status in {"failed", "blocked"} and not body:
        body = str(result.get("error") or "任务没有给出可用的结果。").strip()
    lines = [header]
    if body:
        lines.append("")
        lines.append(body[:1500])
    artifacts = result.get("artifacts") or []
    if artifacts:
        lines.append("")
        lines.append("产物：")
        for row in artifacts[:12]:
            name = row.get("name") or row.get("path") or "产物"
            url = row.get("download_url") or ""
            if url:
                lines.append(f"- [{name}]({url})")
            else:
                lines.append(f"- {name}")
    elif status == "completed":
        lines.append("")
        lines.append("本次运行没有登记产物；报告类任务完成后 PDF 会自动出现在工作台。")
    return "\n".join(lines)


def _start_monitor(workspace: Path, conversation_id: str, message_id: str,
                   job_id: str) -> None:
    with _MONITORS_LOCK:
        if job_id in _MONITORS:
            return
        thread = threading.Thread(
            target=_monitor_job,
            args=(str(workspace), conversation_id, message_id, job_id),
            name=f"work-monitor-{job_id}",
            daemon=True,
        )
        _MONITORS[job_id] = thread
    thread.start()


def _monitor_job(workspace_str: str, conversation_id: str, message_id: str,
                 job_id: str) -> None:
    workspace = Path(workspace_str)
    deadline = time.time() + 60 * 60 * 2
    last_progress = ""
    try:
        while time.time() < deadline:
            time.sleep(3.0)
            record = _record(workspace, job_id)
            status = str(record.get("status") or "")
            event_id = str(record.get("current_event_id") or "")
            if status in TERMINAL_STATUSES:
                finalize_work_message(workspace, conversation_id, message_id)
                return
            if event_id and event_id != last_progress:
                last_progress = event_id
                from partner.web import chat as chat_store
                chat_store.update_message(
                    workspace=workspace, conversation_id=conversation_id,
                    message_id=message_id,
                    text=f"工作执行中…（当前事件：{event_id}）",
                    status="running",
                    extra={"kind": "work", "job_id": job_id,
                           "progress": {"status": status, "current_event_id": event_id,
                                        "elapsed_seconds": round(_elapsed_seconds(record), 1)}},
                )
    except Exception:  # noqa: BLE001 - monitor must never kill the web process
        logger.exception("turn: work monitor failed for %s", job_id)
    finally:
        with _MONITORS_LOCK:
            _MONITORS.pop(job_id, None)


def finalize_work_message(workspace: Path, conversation_id: str,
                          message_id: str) -> dict | None:
    """Rewrite a work bubble with the final summary + artifact links."""
    from partner.web import chat as chat_store
    message = chat_store.find_message(workspace, conversation_id, message_id)
    if not message:
        return None
    extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
    job_id = str(extra.get("job_id") or "").strip()
    if not job_id:
        return None
    result = work_result(workspace, job_id)
    status = str(result.get("status") or "")
    if status not in TERMINAL_STATUSES:
        return None
    done_status = "done" if status == "completed" else "error"
    return chat_store.update_message(
        workspace=workspace, conversation_id=conversation_id,
        message_id=message_id, text=compose_work_text(result),
        status=done_status,
        extra={
            "kind": "work", "job_id": job_id,
            "artifacts": result.get("artifacts") or [],
            "progress": {"status": status, "elapsed_seconds": result.get("elapsed_seconds")},
        },
    )


def finalize_running_work(workspace: Path, conversation: dict) -> bool:
    """Lazily finalize bubbles whose job already reached a terminal state.

    Covers the web-restart case where the in-process monitor thread died.
    """
    from partner.web import chat as chat_store
    changed = False
    for message in conversation.get("messages") or []:
        if message.get("role") != "assistant":
            continue
        extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
        job_id = str(extra.get("job_id") or "").strip()
        if not job_id or message.get("status") not in {"running", "thinking"}:
            continue
        if finalize_work_message(workspace, str(conversation.get("conversation_id")),
                                 str(message.get("message_id") or "")):
            changed = True
    if changed:
        conversation = chat_store.get_conversation(
            workspace, str(conversation.get("conversation_id"))) or conversation
    return changed


def start_work(workspace: Path, conversation_id: str, message_id: str,
               user_text: str) -> str:
    """Create a bounded work job and turn the thinking bubble into a work card."""
    from partner.application.orchestrator import orchestrate_submit
    from partner.web import chat as chat_store
    from partner.web.api import _intent_contract_for_mode

    text = str(user_text or "").strip()
    if not text:
        raise ValueError("message is required")
    mode = "project_iteration"
    contract = _intent_contract_for_mode(mode, text)
    constraints = dict((contract or {}).get("execution_constraints") or {})
    subject = LOCAL_SUBJECT
    result = orchestrate_submit(
        workspace_root=str(workspace),
        text=text,
        channel="web",
        sender_id=f"web:{subject['subject_id']}:01",
        sender_name=str(subject.get("display_name") or "WebUser"),
        persona_hint="01",
        project_id="",
        mode=mode,
        scope="",
        execution_constraints=constraints,
        attachments=None,
        report_policy="milestone",
        request_id="turn_" + uuid.uuid4().hex[:16],
        subject_allowed_instances=subject.get("allowed_instances") or [],
        subject_id=str(subject.get("subject_id") or ""),
        attachments_signature=None,
        intent_contract=contract,
    )
    job_id = str(getattr(result, "job_id", "") or "")
    if not job_id:
        raise RuntimeError("work submission did not return a job id")
    chat_store.update_message(
        workspace=workspace, conversation_id=conversation_id,
        message_id=message_id,
        text=f"已开始工作，正在执行…（任务 {job_id}）",
        status="running",
        extra={"kind": "work", "job_id": job_id,
               "progress": {"status": "queued", "current_event_id": ""}},
    )
    _start_monitor(workspace, conversation_id, message_id, job_id)
    return job_id


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------
def register_turn_routes(app: Any) -> None:
    from partner.web import chat as chat_store

    chat_store.set_work_starter(start_work)

    @app.get("/api/models")
    def models() -> Any:
        _subject()
        return jsonify(model_catalog(_workspace()))

    @app.post("/api/turn")
    def turn_post() -> Any:
        """One message in: auto-routed to a direct answer or a work job."""
        _subject()
        body = request.get_json(silent=True) or {}
        message = str(body.get("message") or "").strip()
        if not message:
            return jsonify({"error": "message is required"}), 400
        conversation_id = str(body.get("conversation_id") or "").strip()
        model = str(body.get("model") or "").strip()
        workspace = _workspace()
        provider = path_for_model(workspace, model)
        if provider is None:
            catalog = model_catalog(workspace)
            return jsonify({"error": "unknown model", "model": model,
                            "models": catalog["models"]}), 400
        try:
            value = chat_store.post_message(
                workspace=workspace, conversation_id=conversation_id,
                text=message, provider=provider, auto_route=True,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except OSError as exc:
            logger.exception("turn: conversation storage failed")
            return jsonify({"error": f"conversation storage unavailable: {exc}"}), 503
        return jsonify({**value, "model": model or model_catalog(workspace)["default"]})

    @app.get("/api/work/<job_id>/result")
    def work_result_view(job_id: str) -> Any:
        _subject()
        record = _record(_workspace(), job_id)
        if not record:
            return jsonify({"error": "job not found"}), 404
        return jsonify(work_result(_workspace(), job_id))

    @app.post("/api/turn/finalize")
    def turn_finalize() -> Any:
        _subject()
        body = request.get_json(silent=True) or {}
        conversation_id = str(body.get("conversation_id") or "").strip()
        message_id = str(body.get("message_id") or "").strip()
        if not conversation_id or not message_id:
            return jsonify({"error": "conversation_id and message_id are required"}), 400
        message = finalize_work_message(_workspace(), conversation_id, message_id)
        if not message:
            return jsonify({"status": "pending"})
        return jsonify({"status": "finalized", "message": message})


__all__ = [
    "register_turn_routes", "model_catalog", "path_for_model", "work_result",
    "compose_work_text", "start_work", "finalize_work_message",
    "finalize_running_work", "TERMINAL_STATUSES",
]
