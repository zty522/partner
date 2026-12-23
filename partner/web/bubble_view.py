"""Unified bubble projection: record layer -> display view (U4/U5).

The record layer (conversation message + extra + job/flow/run_log) is the only
source of truth.  This module is a pure projection: it never inspects frontend
state or legacy display branches, and historical messages and new messages use
exactly the same ``project_bubble`` function.

Contract: ``docs-local/evidence/20261215-unified-flow-bubble/BUBBLE_VIEW.md``.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

BUBBLE_SCHEMA_VERSION = 1
FLOW_TYPES = ("direct", "iteration", "computer_use", "guard")
STATUSES = ("running", "done", "error", "cancelled")
MAX_TITLE = 120
MAX_STEPS = 200
STEP_DETAIL_LIMIT = 240

_KNOWN_MESSAGE_KEYS = {
    "message_id", "id", "role", "text", "ts", "status", "extra", "kind", "job_id",
    "model", "elapsed_seconds", "elapsed", "steps", "artifacts", "progress",
    "attachments", "cua", "images", "error", "final_text", "title", "flow_type",
    "presentation", "conversation_id", "run_log", "created_at", "updated_at",
    # materialized snapshot fields (migration output); never part of the source
    "bubble", "bubble_schema_version", "bubble_sha256",
}
_CUA_ACTION_KEYS = (
    "action_id", "call_id", "app", "action", "session_id", "params_summary",
    "params_digest", "model_fingerprint", "status", "decision", "reason",
    "created_at", "expires_at", "decided_at", "decided_by", "delivered_at",
    "finished_at", "elapsed_ms", "result", "error", "screenshot",
    "screenshot_sha256", "bridge_id",
)
_PENDING_DECISIONS = {"", "pending", "requested", "awaiting", "awaiting_approval"}
_PENDING_STATUSES = {"pending", "requested", "awaiting", "awaiting_approval", "queued"}
_RUNNING_STATUSES = {
    "thinking", "running", "queued", "pending", "started", "in_progress",
    "assigned", "dispatched", "waiting", "preparing", "planning", "working",
}
_DONE_STATUSES = {"done", "completed", "complete", "succeeded", "success", "final", "finalized"}
_ERROR_STATUSES = {"failed", "error", "blocked", "expired", "timeout", "timed_out"}
_CANCELLED_STATUSES = {"cancelled", "canceled", "canceling", "cancelling", "stopped"}
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp")
_IMAGE_KINDS = ("image", "screenshot", "figure", "chart", "photo", "diagram")


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    return ""


def _first(*values: Any) -> Any:
    for value in values:
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, (list, tuple, dict)) and not value:
            continue
        return value
    return None


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return copy.deepcopy(dict(value))
    return {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except ValueError:
            return default
    return default


def _float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def canonical_status(raw: Any, *, default: str = "done") -> str:
    """Map legacy/current status words onto running|done|error|cancelled."""
    text = _text(raw).strip().lower()
    if not text:
        return default
    if text in _CANCELLED_STATUSES:
        return "cancelled"
    if text in _ERROR_STATUSES:
        return "error"
    if text in _DONE_STATUSES:
        return "done"
    if text in _RUNNING_STATUSES:
        return "running"
    return default


def _raw_status(record: Mapping[str, Any], extra: Mapping[str, Any], job: Mapping[str, Any] | None,
                flow_state: Mapping[str, Any] | None) -> str:
    if "status" in record and _text(record.get("status")).strip():
        return _text(record.get("status")).strip()
    if job and _text(job.get("status")).strip():
        return _text(job.get("status")).strip()
    if flow_state and _text(flow_state.get("status")).strip():
        return _text(flow_state.get("status")).strip()
    return "done"


def _normalise_flow(value: Any) -> str:
    text = _text(value).strip().lower().replace("-", "_").replace(" ", "_")
    if not text:
        return ""
    direct = {"direct", "direct_answer", "chat", "answer"}
    computer = {"computer_use", "cua", "computer"}
    guard = {"guard", "self_evolution_guard", "evolution_guard", "self_improvement_cycle",
             "autonomous_evolution", "autonomous_evolution_attempt", "evolution"}
    iteration = {"iteration", "project_iteration", "quick_action", "research_brief",
                 "work", "task", "deep_research", "project"}
    if text in direct:
        return "direct"
    if text in computer:
        return "computer_use"
    if text in guard:
        return "guard"
    if text in iteration:
        return "iteration"
    if "computer_use" in text or "cua" in text:
        return "computer_use"
    if "guard" in text or "self_evol" in text or "self_improv" in text or "autonomous_evolution" in text:
        return "guard"
    if "direct" in text:
        return "direct"
    if any(token in text for token in ("iteration", "quick_action", "research", "project", "work")):
        return "iteration"
    return ""


def _job_record(job: Any) -> dict[str, Any] | None:
    if not isinstance(job, Mapping):
        return None
    if isinstance(job.get("job"), Mapping) and not job.get("job_id") and not job.get("flow_id"):
        return dict(job["job"])
    return dict(job)


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _resolve_job(record: Mapping[str, Any], extra: Mapping[str, Any], job: Any,
                 workspace: str | Path | None) -> tuple[dict[str, Any] | None, str, bool]:
    job_id = _text(_first(extra.get("job_id"), record.get("job_id"), (job or {}).get("job_id") if isinstance(job, Mapping) else None)).strip()
    record_job = _job_record(job)
    if record_job is not None:
        return record_job, job_id or _text(record_job.get("job_id")), False
    if job_id and workspace:
        path = Path(workspace) / "state" / "application" / "jobs" / f"{job_id}.json"
        loaded = _load_json(path)
        if loaded is not None:
            return loaded, job_id, False
        return None, job_id, True
    return None, job_id, bool(job_id)


def _resolve_flow(job: Mapping[str, Any] | None, flow_state: Any,
                  workspace: str | Path | None) -> tuple[dict[str, Any] | None, bool]:
    if isinstance(flow_state, Mapping):
        if isinstance(flow_state.get("flow"), Mapping) and not flow_state.get("flow_id"):
            return dict(flow_state["flow"]), False
        return dict(flow_state), False
    flow_id = _text((job or {}).get("flow_id")).strip()
    if flow_id and workspace:
        from partner.web import bubble_flows

        # Compact, cached projection of the flow file: enough for the legacy
        # steps/status/title fallbacks and shared with the trace builder (avoids
        # parsing a multi-MB flow JSON twice per bubble).
        loaded = bubble_flows.load_flow_enrichment(workspace, flow_id)
        if loaded:
            return loaded, False
    return None, False


def _cua_raw(record: Mapping[str, Any], extra: Mapping[str, Any], job: Mapping[str, Any] | None) -> dict[str, Any] | None:
    for value in (record.get("cua"), extra.get("cua"), (job or {}).get("cua"),
                  ((job or {}).get("metadata") or {}).get("cua") if isinstance((job or {}).get("metadata"), Mapping) else None):
        if isinstance(value, Mapping) and value:
            return dict(value)
    return None


def _normalise_cua_action(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    out = copy.deepcopy(dict(raw))
    action_id = _text(_first(raw.get("action_id"), raw.get("id"))).strip()
    out["action_id"] = action_id
    out["app"] = _text(raw.get("app"))
    out["action"] = _text(raw.get("action"))
    out["status"] = _text(raw.get("status"))
    out["decision"] = _text(raw.get("decision"))
    out["reason"] = _text(raw.get("reason"))
    out["error"] = _text(raw.get("error"))
    out["result"] = _text(raw.get("result"))
    if "elapsed_ms" in raw:
        value = _float(raw.get("elapsed_ms"))
        if value is not None:
            out["elapsed_ms"] = round(value, 1)
    screenshot = raw.get("screenshot")
    shot_url = _text(raw.get("screenshot_url")).strip()
    if not shot_url and action_id and (raw.get("screenshot_sha256") or screenshot):
        ts = _first(raw.get("finished_at"), raw.get("screenshot_sha256"), action_id)
        shot_url = f"/api/cua/actions/{action_id}/screenshot?ts={ts}"
    if shot_url:
        out["screenshot_url"] = shot_url
    # Ensure every canonical key exists, keeping unknown keys untouched.
    for key in _CUA_ACTION_KEYS:
        if key not in out:
            out[key] = None if key in {"screenshot", "finished_at", "decided_at", "expires_at",
                                      "delivered_at", "elapsed_ms", "params_summary"} else ""
    if "screenshot" in out and out["screenshot"] is None:
        out.pop("screenshot", None)
    return out


def _normalise_cua(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if not raw:
        return None
    actions_in = raw.get("actions")
    actions = [a for a in (_normalise_cua_action(item) for item in _list(actions_in)) if a]
    approvals_in = raw.get("approvals")
    if isinstance(approvals_in, list):
        approvals = [a for a in (_normalise_cua_action(item) for item in approvals_in) if a]
    else:
        approvals = []
    if not approvals:
        for action in actions:
            status = _text(action.get("status")).strip().lower()
            decision = _text(action.get("decision")).strip().lower()
            decided = action.get("decided_at") not in (None, "", 0)
            if (decision in _PENDING_DECISIONS and not decided) or (status in _PENDING_STATUSES and not decided):
                approvals.append(action)
    if not actions and not approvals:
        return None
    out = copy.deepcopy(raw)
    out["actions"] = actions
    out["approvals"] = approvals
    return out


def _artifact_url(raw: Mapping[str, Any]) -> str:
    explicit = _text(_first(raw.get("url"), raw.get("download_url"), raw.get("href"))).strip()
    if explicit:
        return explicit
    artifact_id = _text(raw.get("artifact_id") or raw.get("id")).strip()
    if artifact_id:
        return f"/api/artifacts/{artifact_id}/download"
    return ""


def _normalise_artifact(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    out = copy.deepcopy(dict(raw))
    name = _text(_first(raw.get("name"), raw.get("title"))).strip()
    path = _text(raw.get("path")).strip()
    if not name and path:
        name = Path(path).name
    out["name"] = name or "产物"
    out["kind"] = _text(_first(raw.get("kind"), raw.get("media_type"))).strip()
    out["url"] = _artifact_url(raw)
    sha = _text(_first(raw.get("sha256"), raw.get("sha"), raw.get("hash"))).strip()
    if sha:
        out["sha256"] = sha
    else:
        out.setdefault("sha256", "")
    out["artifact_id"] = _text(raw.get("artifact_id") or raw.get("id")).strip()
    if "size_bytes" in raw and _float(raw.get("size_bytes")) is not None:
        out["size_bytes"] = int(_float(raw.get("size_bytes")) or 0)
    return out


def _is_image_artifact(artifact: Mapping[str, Any]) -> bool:
    kind = _text(_first(artifact.get("kind"), artifact.get("media_type"))).lower()
    name = _text(_first(artifact.get("name"), artifact.get("path"))).lower()
    if any(token in kind for token in _IMAGE_KINDS):
        return True
    return name.endswith(_IMAGE_SUFFIXES)


def _normalise_attachment(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    out = copy.deepcopy(dict(raw))
    name = _text(_first(raw.get("name"), raw.get("filename"))).strip()
    if not name and raw.get("path"):
        name = Path(_text(raw.get("path"))).name
    url = _text(_first(raw.get("url"), raw.get("download_url"))).strip()
    content_type = _text(_first(raw.get("content_type"), raw.get("mime"), raw.get("media_type"))).strip()
    is_image = raw.get("is_image")
    if not isinstance(is_image, bool):
        is_image = content_type.lower().startswith("image/") or name.lower().endswith(_IMAGE_SUFFIXES)
    size = _float(raw.get("size"))
    if size is None:
        size = _float(raw.get("size_bytes"))
    out.update({
        "name": name or "附件",
        "size": int(size) if size is not None else 0,
        "content_type": content_type,
        "is_image": bool(is_image),
        "url": url,
    })
    sha = _text(_first(raw.get("sha256"), raw.get("sha"))).strip()
    if sha:
        out["sha256"] = sha
    return out


def _normalise_step(raw: Any, *, default_kind: str = "step") -> dict[str, Any] | None:
    if isinstance(raw, str):
        label = raw.strip()
        if not label:
            return None
        return {"ts": "", "label": label, "detail": "", "status": "", "event_id": "",
                "kind": default_kind}
    if not isinstance(raw, Mapping):
        return None
    out = copy.deepcopy(dict(raw))
    ts = _first(raw.get("ts"), raw.get("at"), raw.get("timestamp"), raw.get("created_at"))
    label = _first(raw.get("label"), raw.get("name"), raw.get("event_type"), raw.get("node_id"),
                   raw.get("event_id"), raw.get("title"))
    detail = _first(raw.get("detail"), raw.get("message"), raw.get("summary"), raw.get("description"))
    status = _first(raw.get("status"), raw.get("phase"), raw.get("state"))
    event_id = _first(raw.get("event_id"), raw.get("id"))
    kind = _text(raw.get("kind")).strip() or default_kind
    out.update({
        "ts": _text(ts),
        "label": _text(label),
        "detail": _text(detail)[:4000],
        "status": _text(status),
        "event_id": _text(event_id),
        "kind": kind,
    })
    cua = raw.get("cua")
    if isinstance(cua, Mapping):
        out["cua"] = copy.deepcopy(dict(cua))
    elif kind == "cua" or str(event_id or "").startswith("cua:") or any(
            key in raw for key in ("action_id", "app", "action")):
        cua_payload = {key: copy.deepcopy(raw[key]) for key in _CUA_ACTION_KEYS if key in raw}
        if _text(raw.get("action")) or _text(raw.get("action_id")) or _text(raw.get("app")):
            out["cua"] = cua_payload
    return out


def _normalise_steps(raw: Any, *, default_kind: str = "step") -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for item in _list(raw):
        step = _normalise_step(item, default_kind=default_kind)
        if step is not None:
            steps.append(step)
    return steps


def _inline_run_log_rows(record: Mapping[str, Any], extra: Mapping[str, Any],
                         job: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    raw = _first(record.get("run_log"), extra.get("run_log"))
    if isinstance(raw, Mapping):
        raw = _first(raw.get("events"), raw.get("rows"), raw.get("items"))
    if isinstance(raw, list) and raw:
        return [item for item in raw if isinstance(item, Mapping)]
    if job:
        for key in ("run_log", "events", "event_log"):
            value = job.get(key)
            if isinstance(value, Mapping):
                value = _first(value.get("events"), value.get("rows"), value.get("items"))
            if isinstance(value, list) and value:
                return [item for item in value if isinstance(item, Mapping)]
    return []


def _run_log_events(record: Mapping[str, Any], extra: Mapping[str, Any],
                    job: Mapping[str, Any] | None, workspace: str | Path | None) -> list[dict[str, Any]]:
    inline = _inline_run_log_rows(record, extra, job)
    if inline:
        return inline
    job_id = _text(_first(extra.get("job_id"), record.get("job_id"), (job or {}).get("job_id"))).strip()
    if job_id and workspace:
        from partner.web import bubble_flows

        return bubble_flows.load_run_log_data(workspace, job_id).get("event_rows") or []
    return []


def _steps_from_run_log(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    candidates = [row for row in events if _text(row.get("kind")) == "event" or row.get("node_id")]
    if not candidates:
        return []
    finished = [row for row in candidates if _text(row.get("phase")).lower() == "finished"]
    chosen = finished or candidates
    steps: list[dict[str, Any]] = []
    for row in chosen[-MAX_STEPS:]:
        status = _text(_first(row.get("status"), row.get("phase")))
        label = _text(_first(row.get("event_type"), row.get("node_id"), row.get("event_id")))
        node = _text(row.get("node_id"))
        detail_parts = [part for part in (_text(row.get("phase")), status if status != _text(row.get("phase")) else "") if part]
        duration = _float(row.get("duration_ms"))
        if duration is not None:
            detail_parts.append(f"{round(duration, 1)}ms")
        error = _text(_first(row.get("error"), (row.get("output") or {}).get("error") if isinstance(row.get("output"), Mapping) else ""))
        if error:
            detail_parts.append(error[:180])
        steps.append({
            "ts": _text(row.get("at")),
            "label": label,
            "detail": " · ".join(detail_parts)[:STEP_DETAIL_LIMIT],
            "status": status,
            "event_id": _text(row.get("event_id")),
            "kind": "event",
            "node_id": node,
            "event_type": _text(row.get("event_type")),
        })
    return steps


def _steps_from_flow(flow_state: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not flow_state:
        return []
    summaries = flow_state.get("node_summaries")
    if not isinstance(summaries, Mapping) or not summaries:
        return []
    order: list[str] = []
    for key in ("completed_node_ids", "failed_node_ids", "skipped_node_ids", "ready_node_ids"):
        for node in _list(flow_state.get(key)):
            name = _text(node)
            if name and name not in order:
                order.append(name)
    for name in summaries:
        if name not in order:
            order.append(str(name))
    event_ids = flow_state.get("node_event_ids") if isinstance(flow_state.get("node_event_ids"), Mapping) else {}
    steps: list[dict[str, Any]] = []
    for name in order:
        row = summaries.get(name)
        if not isinstance(row, Mapping):
            continue
        summary = _text(_first(row.get("summary"), row.get("message"), row.get("error")))
        steps.append({
            "ts": _text(_first(flow_state.get("updated_at"), flow_state.get("created_at"))),
            "label": str(row.get("label") or name),
            "detail": summary[:STEP_DETAIL_LIMIT],
            "status": _text(_first(row.get("status"), row.get("phase"))),
            "event_id": _text(event_ids.get(name)),
            "kind": "flow_node",
            "node_id": name,
        })
    return steps[-MAX_STEPS:]


def _normalise_progress(record: Mapping[str, Any], extra: Mapping[str, Any],
                        job: Mapping[str, Any] | None, flow_state: Mapping[str, Any] | None,
                        status: str) -> dict[str, Any]:
    raw = record.get("progress") if isinstance(record.get("progress"), Mapping) else extra.get("progress")
    progress = copy.deepcopy(dict(raw)) if isinstance(raw, Mapping) else {}
    raw_status = _text(progress.get("status"))
    if not raw_status:
        raw_status = _text((job or {}).get("status")) or _text((flow_state or {}).get("status")) or status
    completed_raw = progress.get("completed_events")
    if isinstance(completed_raw, list):
        completed = len(completed_raw)
    elif completed_raw is None:
        completed_ids = []
        if job:
            completed_ids = _list(job.get("completed_event_ids"))
        if not completed_ids and flow_state:
            completed_ids = _list(flow_state.get("completed_node_ids"))
        completed = len(completed_ids)
    else:
        completed = max(0, _int(completed_raw))
    current_event = _text(_first(progress.get("current_event_id"), (job or {}).get("current_event_id"),
                                  (flow_state or {}).get("current_event_id")))
    phase_label = _text(_first(progress.get("phase_label"), extra.get("phase_label"),
                                ((job or {}).get("metadata") or {}).get("phase_label")
                                if isinstance((job or {}).get("metadata"), Mapping) else ""))
    progress.update({
        "status": raw_status,
        "current_event_id": current_event,
        "completed_events": completed,
        "phase_label": phase_label,
    })
    return progress


def _image_entry(url: str, name: str, source: str, **extra: Any) -> dict[str, Any] | None:
    if not url:
        return None
    out = {"url": url, "name": name or "图片", "source": source}
    for key, value in extra.items():
        if value not in (None, ""):
            out[key] = value
    return out


def _selected_cua_shots(cua: Mapping[str, Any] | None) -> set[str] | None:
    """Action ids whose screenshots belong in the bubble (2026-12-23).

    The planner flags only the screenshots that are the actual result with
    ``attach``; plain screenshots feed the model's next round but must not
    flood the user's bubble.  Legacy records without the flag keep showing
    every screenshot, and a flagged record with nothing attached falls back to
    its last screenshot.
    """
    actions = [a for a in (cua or {}).get("actions") or [] if isinstance(a, Mapping)]
    if not actions:
        return None
    if not any("attach" in a for a in actions):
        return None
    chosen = {str(a.get("action_id") or "") for a in actions if a.get("attach")}
    chosen.discard("")
    if not chosen:
        shots = [a for a in actions
                 if a.get("screenshot_url") or a.get("screenshot_sha256") or a.get("screenshot")]
        if shots:
            chosen.add(str(shots[-1].get("action_id") or ""))
        chosen.discard("")
    return chosen


def _collect_images(attachments: list[dict[str, Any]], artifacts: list[dict[str, Any]],
                    cua: dict[str, Any] | None, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    images: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(entry: dict[str, Any] | None) -> None:
        if not entry:
            return
        key = entry.get("url") or entry.get("sha256") or ""
        if not key or key in seen:
            return
        seen.add(key)
        images.append(entry)

    for attachment in attachments:
        if attachment.get("is_image"):
            add(_image_entry(attachment.get("url", ""), attachment.get("name", ""), "attachment",
                             sha256=attachment.get("sha256")))
    for artifact in artifacts:
        if _is_image_artifact(artifact):
            add(_image_entry(artifact.get("url", ""), artifact.get("name", ""), "artifact",
                             sha256=artifact.get("sha256"), artifact_id=artifact.get("artifact_id")))
    chosen_shots = _selected_cua_shots(cua)
    for action in (cua or {}).get("actions") or []:
        if not isinstance(action, Mapping):
            continue
        if chosen_shots is not None and str(action.get("action_id") or "") not in chosen_shots:
            continue
        url = _text(_first(action.get("screenshot_url"), action.get("url")))
        if not url:
            shot = action.get("screenshot")
            if isinstance(shot, Mapping):
                url = _text(_first(shot.get("url"), shot.get("download_url")))
        if not url and action.get("action_id") and (action.get("screenshot_sha256") or action.get("screenshot")):
            # 2026-12-22: actions recorded by the Freefall engine keep only the
            # screenshot descriptor (path/bytes/sha); derive the served URL from
            # the action id so the bubble still shows the image.
            base = _text(action.get("action_id")).strip()
            url = f"/api/cua/actions/{base}/screenshot?ts={_first(action.get('screenshot_sha256'), base)}"
        if url:
            add(_image_entry(url, f"{_text(action.get('app'))}-{_text(action.get('action'))}.png", "cua",
                             sha256=action.get("screenshot_sha256"), action_id=action.get("action_id")))
    for step in steps:
        cua_step = step.get("cua") if isinstance(step.get("cua"), Mapping) else {}
        if not cua_step:
            continue
        if chosen_shots is not None and str(cua_step.get("action_id") or "") not in chosen_shots:
            continue
        url = _text(_first(cua_step.get("screenshot_url"), cua_step.get("url")))
        if not url and cua_step.get("action_id") and (cua_step.get("screenshot_sha256") or cua_step.get("screenshot")):
            base = _text(cua_step.get("action_id"))
            url = f"/api/cua/actions/{base}/screenshot?ts={_first(cua_step.get('finished_at'), cua_step.get('screenshot_sha256'), base)}"
        if url:
            add(_image_entry(url, f"{_text(cua_step.get('app'))}-{_text(cua_step.get('action'))}.png", "cua",
                             sha256=cua_step.get("screenshot_sha256"), action_id=cua_step.get("action_id")))
    return images


def _infer_flow(record: Mapping[str, Any], extra: Mapping[str, Any], job: Mapping[str, Any] | None,
                flow_state: Mapping[str, Any] | None, cua: dict[str, Any] | None,
                steps: list[dict[str, Any]], artifacts: list[dict[str, Any]]) -> str:
    explicit = _first(
        record.get("flow_type"), extra.get("flow_type"), extra.get("route"), record.get("route"),
        (job or {}).get("route"), (job or {}).get("flow_type"),
        (flow_state or {}).get("flow_type"),
    )
    mapped = _normalise_flow(explicit)
    if mapped:
        return mapped
    raw_kind = _text(_first(record.get("kind"), extra.get("kind"))).strip().lower()
    if cua is not None or raw_kind in {"cua", "computer_use"} or any(
            step.get("kind") == "cua" for step in steps):
        return "computer_use"
    if raw_kind in {"evolution", "guard"}:
        return "guard"
    if _text(extra.get("queue_id")).strip() or _text(extra.get("production_effective")).strip():
        return "guard"
    job_id = _text(_first(extra.get("job_id"), record.get("job_id"))).strip()
    if job or flow_state or job_id or raw_kind == "work" or steps or artifacts or record.get("progress") or extra.get("progress"):
        return "iteration"
    return "direct"


def _cua_screenshot_attachments(cua: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Expose CUA screenshots as downloadable bubble attachments (2026-12-17).

    The same images also render in the bubble body via ``_collect_images``;
    this adds a downloadable attachment entry (name/size/url/sha256) so users
    can save the screenshot from the message, like a regular uploaded file.
    """
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    chosen_shots = _selected_cua_shots(cua)
    for action in (cua or {}).get("actions") or []:
        if not isinstance(action, Mapping):
            continue
        if chosen_shots is not None and str(action.get("action_id") or "") not in chosen_shots:
            continue
        url = _text(_first(action.get("screenshot_url"), action.get("url"))).strip()
        shot = action.get("screenshot") if isinstance(action.get("screenshot"), Mapping) else {}
        if not url and isinstance(shot, Mapping):
            url = _text(_first(shot.get("url"), shot.get("download_url"))).strip()
        if not url and action.get("action_id") and (action.get("screenshot_sha256") or shot):
            base = _text(action.get("action_id")).strip()
            url = f"/api/cua/actions/{base}/screenshot?ts={_first(action.get('screenshot_sha256'), base)}"
        if not url or url in seen:
            continue
        seen.add(url)
        app = _text(action.get("app")).strip() or "cua"
        action_name = _text(action.get("action")).strip() or "screenshot"
        try:
            size = int(_first(shot.get("bytes"), shot.get("size"), shot.get("size_bytes")) or 0)
        except (TypeError, ValueError):
            size = 0
        entry = _normalise_attachment({
            "name": f"{app}-{action_name}.png",
            "size": size,
            "content_type": "image/png",
            "is_image": True,
            "url": url,
            "sha256": _text(_first(action.get("screenshot_sha256"), shot.get("sha256"))).strip(),
            "source": "cua",
            "action_id": _text(action.get("action_id")).strip(),
        })
        if entry:
            out.append(entry)
    return out


_CUA_ARTIFACT_PATH_RE = re.compile(
    r"(?:file://)?(?:[A-Za-z]:[\\/]|/)?[^\s`'\"<>()（）\[\]]*[\\/]state[\\/]cua[\\/]artifacts[\\/]"
    r"[A-Za-z0-9_.-]+\.(?:png|jpe?g|webp)",
    re.IGNORECASE,
)


def _sanitize_cua_artifact_text(text: str) -> str:
    """Drop server-side CUA artifact paths from user-visible bubble text.

    2026-12-17: screenshots are shown in the bubble body and as attachments;
    old replies (and models that echo the tool's artifact path) must not leak
    the server workspace path (e.g. ``<workspace>/state/cua/artifacts/...``) or
    the relative ``state/cua/artifacts/...`` path to the user.
    """
    value = str(text or "")
    if not value:
        return value

    def repl(match: re.Match[str]) -> str:
        return "截图（见下方图片/附件）"

    cleaned = _CUA_ARTIFACT_PATH_RE.sub(repl, value)
    # Any leftover relative marker without a file extension.
    cleaned = cleaned.replace("state/cua/artifacts/", "截图附件/")
    return cleaned


def _title_for(flow_type: str, record: Mapping[str, Any], extra: Mapping[str, Any],
               job: Mapping[str, Any] | None, flow_state: Mapping[str, Any] | None) -> str:
    explicit = _text(_first(record.get("title"), extra.get("title"), (job or {}).get("title"),
                            (flow_state or {}).get("title"))).strip()
    if explicit:
        return explicit[:MAX_TITLE]
    if flow_type == "iteration":
        return "任务执行"
    if flow_type == "computer_use":
        return "电脑操作"
    if flow_type == "guard":
        return "自进化/安全边界"
    return "对话"


def project_bubble(record: Mapping[str, Any], *, job: Any = None, flow_state: Any = None,
                   workspace: str | Path | None = None) -> dict[str, Any]:
    """Project one recorded message (+ optional job/flow/run_log) into a BubbleView.

    The projection is deterministic for the same record/job/flow inputs and does
    not depend on any UI state.  Missing jobs/flows/run logs degrade gracefully;
    unknown fields are preserved under ``extra`` (and on nested items).
    """
    record = record if isinstance(record, Mapping) else {}
    raw_extra = record.get("extra") if isinstance(record.get("extra"), Mapping) else {}
    extra = copy.deepcopy(dict(raw_extra))
    for key, value in record.items():
        if key not in _KNOWN_MESSAGE_KEYS and key not in extra:
            extra[key] = copy.deepcopy(value)

    job_record, job_id, job_missing = _resolve_job(record, extra, job, workspace)
    flow, _ = _resolve_flow(job_record, flow_state, workspace)
    cua = _normalise_cua(_cua_raw(record, extra, job_record))

    # Steps: explicit record/extra steps win; otherwise run_log, then flow nodes.
    explicit_steps = _first(record.get("steps"), extra.get("steps"))
    steps = _normalise_steps(explicit_steps, default_kind="step") if isinstance(explicit_steps, list) else []
    steps_source = "explicit" if steps else "none"
    inline_run_log = _inline_run_log_rows(record, extra, job_record)
    if not steps:
        events = _run_log_events(record, extra, job_record, workspace)
        steps = _steps_from_run_log(events)
        if steps:
            steps_source = "run_log"
    if not steps:
        steps = _steps_from_flow(flow)
        if steps:
            steps_source = "flow"
    steps = steps[:MAX_STEPS]

    # Artifacts: explicit first, then presentation fallback, then job metadata.
    raw_artifacts = _first(
        record.get("artifacts"), extra.get("artifacts"),
        (extra.get("presentation") or {}).get("artifacts") if isinstance(extra.get("presentation"), Mapping) else None,
        ((job_record or {}).get("metadata") or {}).get("artifacts") if isinstance((job_record or {}).get("metadata"), Mapping) else None,
        (job_record or {}).get("artifacts"),
    )
    artifacts = [a for a in (_normalise_artifact(item) for item in _list(raw_artifacts)) if a]

    raw_attachments = _first(
        record.get("attachments"), extra.get("attachments"),
        (job_record or {}).get("attachments"),
    )
    attachments = [a for a in (_normalise_attachment(item) for item in _list(raw_attachments)) if a]

    images = _collect_images(attachments, artifacts, cua, steps)
    # 2026-12-17: CUA screenshots are also exposed as downloadable attachments
    # on the assistant bubble (in addition to the body image grid).  Built
    # after _collect_images so the body image keeps source="cua" (label 截图).
    attachments = attachments + _cua_screenshot_attachments(cua)
    flow_type = _infer_flow(record, extra, job_record, flow, cua, steps, artifacts)
    title = _title_for(flow_type, record, extra, job_record, flow)

    role = "user" if _text(record.get("role")).strip().lower() == "user" else "assistant"
    raw_status = _raw_status(record, extra, job_record, flow)
    status = canonical_status(raw_status, default="done")
    error = _text(_first(record.get("error"), extra.get("error"), (job_record or {}).get("error"),
                         (flow or {}).get("error"))).strip()

    final_text = _text(record.get("text"))
    if not final_text.strip():
        final_text = _text(_first(
            extra.get("final_text"), extra.get("answer"),
            (extra.get("presentation") or {}).get("answer") if isinstance(extra.get("presentation"), Mapping) else None,
            (job_record or {}).get("final_text"),
            ((job_record or {}).get("metadata") or {}).get("turn_reply") if isinstance((job_record or {}).get("metadata"), Mapping) else None,
        ))

    final_text = _sanitize_cua_artifact_text(final_text)

    elapsed = _float(_first(
        extra.get("elapsed_seconds"), record.get("elapsed_seconds"), record.get("elapsed"),
        (extra.get("progress") or {}).get("elapsed_seconds") if isinstance(extra.get("progress"), Mapping) else None,
    ))
    if elapsed is None and job_record:
        finished = job_record.get("finished_at")
        started = job_record.get("started_at") or job_record.get("created_at")
        try:
            from datetime import datetime
            if finished and started:
                delta = (datetime.fromisoformat(str(finished).replace("Z", "+00:00"))
                         - datetime.fromisoformat(str(started).replace("Z", "+00:00"))).total_seconds()
                if delta >= 0:
                    elapsed = delta
        except (TypeError, ValueError):
            elapsed = None
    if elapsed is not None:
        elapsed = round(elapsed, 1)

    model = _text(_first(record.get("model"), extra.get("model"),
                         ((job_record or {}).get("metadata") or {}).get("model") if isinstance((job_record or {}).get("metadata"), Mapping) else None)).strip()

    progress = _normalise_progress(record, extra, job_record, flow, status)

    job_id_value = _text(_first(extra.get("job_id"), record.get("job_id"), job_id)).strip()
    if job_missing:
        extra["job_missing"] = True

    # Additive structured trace: plan blocks + flow boxes + events (legacy
    # fields above stay intact for compatibility).  ``bubble_flows`` projects
    # run_log/event_flows first and falls back to steps/cua for old bubbles.
    from partner.web import bubble_flows

    trace = bubble_flows.build_bubble_trace(
        record=record, extra=raw_extra, job=job_record, job_id=job_id_value,
        workspace=workspace, flow_state=flow, inline_run_log=inline_run_log,
        cua=cua, steps=steps, steps_source=steps_source,
        legacy_flow_type=flow_type, bubble_status=status, raw_status=raw_status,
        elapsed=elapsed, ts=_text(_first(record.get("ts"), record.get("created_at"))).strip(),
        normalise_action=_normalise_cua_action,
    )

    # Keep the original extra under bubble.extra, including unknown top-level keys.
    view: dict[str, Any] = {
        "schema_version": BUBBLE_SCHEMA_VERSION,
        "message_id": _text(_first(record.get("message_id"), record.get("id"))).strip(),
        "role": role,
        "flow_type": flow_type,
        "title": title,
        "final_text": final_text,
        "text": final_text,
        "ts": _text(_first(record.get("ts"), record.get("created_at"))).strip(),
        "status": status,
        "error": error,
        "elapsed": elapsed,
        "model": model,
        "steps": steps,
        "progress": progress,
        "artifacts": artifacts,
        "attachments": attachments,
        "images": images,
        "cua": cua,
        "job_id": job_id_value,
        "kind": _text(_first(record.get("kind"), raw_extra.get("kind"))).strip(),
        "extra": extra,
        # Additive unified trace (2026-12-17); legacy fields above are unchanged.
        "trace_version": trace["trace_version"],
        "plan": trace["plan"],
        "flows": trace["flows"],
        "trace": trace["trace"],
        "internal_flows": trace["internal_flows"],
    }
    return view


def _job_map(jobs: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(jobs, Mapping):
        for key, value in jobs.items():
            out[str(key)] = value
            if isinstance(value, Mapping):
                jid = _text(value.get("job_id")).strip()
                if jid:
                    out.setdefault(jid, value)
    elif isinstance(jobs, (list, tuple)):
        for value in jobs:
            if isinstance(value, Mapping):
                jid = _text(value.get("job_id")).strip()
                if jid:
                    out[jid] = value
    return out


def project_conversation(conversation: Mapping[str, Any] | None, *, workspace: str | Path | None = None,
                         jobs: Any = None, flow_states: Any = None) -> dict[str, Any]:
    """Project every message in a conversation with the same ``project_bubble``.

    ``jobs``/``flow_states`` may be mappings keyed by job/flow id (or lists of
    records); ``workspace`` allows best-effort loading of missing job/flow/run
    logs.  Returns ``{conversation_id, messages:[BubbleView...], count}``.
    """
    conversation = conversation if isinstance(conversation, Mapping) else {}
    job_index = _job_map(jobs)
    flow_index: dict[str, Any] = {}
    if isinstance(flow_states, Mapping):
        flow_index.update({str(k): v for k, v in flow_states.items()})
        for key, value in list(flow_index.items()):
            if isinstance(value, Mapping):
                fid = _text(value.get("flow_id")).strip()
                if fid:
                    flow_index.setdefault(fid, value)
    bubbles: list[dict[str, Any]] = []
    for raw in _list(conversation.get("messages")):
        message = raw if isinstance(raw, Mapping) else {}
        extra = message.get("extra") if isinstance(message.get("extra"), Mapping) else {}
        job_id = _text(_first(extra.get("job_id"), message.get("job_id"))).strip()
        job = job_index.get(job_id) if job_id else None
        flow = None
        if job_id and job_id in flow_index:
            flow = flow_index[job_id]
        elif isinstance(job, Mapping) and _text(job.get("flow_id")).strip():
            flow = flow_index.get(_text(job.get("flow_id")).strip())
        bubbles.append(project_bubble(message, job=job, flow_state=flow, workspace=workspace))
    return {
        "conversation_id": _text(conversation.get("conversation_id")).strip(),
        "messages": bubbles,
        "count": len(bubbles),
    }


__all__ = [
    "BUBBLE_SCHEMA_VERSION", "FLOW_TYPES", "STATUSES", "canonical_status",
    "project_bubble", "project_conversation",
]
