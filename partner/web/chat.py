"""Conversation store + background chat replies for the web console.

A conversation is one JSON file under ``<workspace>/conversations/``.
``POST /api/chat`` appends the user turn plus an assistant placeholder
(``status="thinking"``) and returns immediately; a daemon thread asks the
configured LLM (``partner.adapters.direct_api.chat``) and rewrites the
placeholder with the final answer (``status="done"`` or ``"error"``).

Storage format::

    {"conversation_id": "conv_<12hex>", "title": "...",
     "created_at": "<iso8601 utc>", "updated_at": "<iso8601 utc>",
     "messages": [{"message_id": "msg_...", "role": "user"|"assistant",
                   "text": "...", "ts": "<iso8601 utc>",
                   "status": "done"|"thinking"|"error",
                   "extra": {"kind": "work", "job_id": "job_...",
                             "steps": [{"ts": ..., "label": "执行",
                                        "detail": "...", "status": "ok"}]}}]}

Work bubbles are append-only: ``append_step`` only ever appends to
``extra["steps"]`` (never rewrites ``text``), and ``extra["progress"]`` /
``extra["elapsed_seconds"]`` are updated in place while the job runs.  The
final ``text`` is written exactly once when the job reaches a terminal state.

Writes are atomic (temp file + ``os.replace``) so a crash never leaves a
half-written conversation behind.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("partner.web.chat")

SYSTEM_PROMPT = "你是 Partner 研究助手，开头直接给出答案，省去问候。代码示例用带语言标签的 Markdown 代码块。不确定的内容明确说明。"
MAX_REPLY_TOKENS = 2048
MAX_HISTORY_MESSAGES = 40
STALE_THINKING_SECONDS = 900.0
WORK_STEP_LIMIT = 40
WORK_STEP_DETAIL_LIMIT = 200
CONVERSATION_ID_RE = re.compile(r"^conv_[0-9a-f]{12}$")

_WRITE_LOCK = threading.RLock()
_ACTIVE: dict[str, threading.Thread] = {}
# Sidebar summaries re-read every conversation file.  On a slow home
# filesystem (192 tiny reads measured at 16-18s under concurrent polling)
# that made page loads hang, so cache the computed rows briefly and clear
# the cache on every conversation write.
_SUMMARY_CACHE: dict[str, tuple[float, list[dict]]] = {}
_SUMMARY_CACHE_TTL_SECONDS = 20.0

# Auto-routing: the chat model decides whether a message can be answered
# directly or must become a bounded work job.  The web layer installs the
# starter callback so this module stays free of job/orchestrator imports.
WORK_MARKER = "WORK_REQUIRED"
ROUTER_INSTRUCTION = (
    "路由规则：如果这条用户消息只需要你直接回答（闲聊、解释、询问、建议、"
    "对已有结果做说明），就直接用中文回答，不要提及本规则。"
    f"如果它需要多步骤执行（查找资料、读取/修改文件、生成报告或简报、"
    f"检查服务、整理数据、跑测试、研究调研、分析产物），不要尝试回答，"
    f"只输出一行 {WORK_MARKER}，不要输出其它任何内容。"
)
_WORK_STARTER = None

# Direct answers: the web layer installs an AgentLoop-backed answerer so this
# module keeps conversation storage but no longer owns the model call.  The
# callback is ``answerer(workspace, conversation_id, message_id, user_text,
# provider)`` and writes the assistant bubble itself.
_DIRECT_ANSWERER = None


def set_direct_answerer(answerer) -> None:
    """Install the callback used for auto-routed direct chat turns."""
    global _DIRECT_ANSWERER
    _DIRECT_ANSWERER = answerer


def set_work_starter(starter) -> None:
    """Install the callback that turns a routed message into a work job.

    ``starter(workspace, conversation_id, message_id, user_text) -> job_id``.
    """
    global _WORK_STARTER
    _WORK_STARTER = starter


def is_work_marker(answer: str) -> bool:
    """True only when the reply is exactly the router marker (one line)."""
    lines = [line.strip() for line in str(answer or "").splitlines() if line.strip()]
    if not lines:
        return False
    first = lines[0].upper().lstrip("\"'`")
    if not first.startswith(WORK_MARKER):
        return False
    rest = first[len(WORK_MARKER):].strip(" \t:.-")
    return rest == ""


# ---------------------------------------------------------------------------
# ids / paths / time
# ---------------------------------------------------------------------------
def new_conversation_id() -> str:
    return "conv_" + uuid.uuid4().hex[:12]


def valid_conversation_id(conversation_id: object) -> bool:
    return bool(CONVERSATION_ID_RE.match(str(conversation_id or "")))


def conversations_root(workspace: Path | str) -> Path:
    return Path(workspace).expanduser().resolve() / "conversations"


def _conversation_path(workspace: Path | str, conversation_id: str) -> Path:
    if not valid_conversation_id(conversation_id):
        raise ValueError("invalid conversation_id")
    return conversations_root(workspace) / f"{conversation_id}.json"


def _now() -> str:
    # Microsecond precision: /api/conversations orders by ``updated_at`` and
    # two turns inside the same second must still sort deterministically.
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _message_id() -> str:
    return "msg_" + uuid.uuid4().hex[:12]


def _title_from(text: str) -> str:
    flat = " ".join(str(text or "").split())
    flat = re.sub(r"^(?:你好[，,！! ]*)?(?:请问|麻烦|请)?(?:帮我|给我)?(?:写|展示|介绍|解释|讲解|生成)(?:一下|一个|一段|一份)?", "", flat)
    flat = re.sub(r"(?:给我看(?:看)?|给我|一下)[。！？? ]*$", "", flat)
    return flat.strip(" ，,。！？?")[:12] or "新对话"


def update_title(workspace: Path | str, conversation_id: str, title: str, *,
                 automatic: bool = False) -> dict | None:
    """User- or model-authored conversation title."""

    clean = " ".join(str(title or "").split())[:60].strip()
    if not clean or not valid_conversation_id(conversation_id):
        return None
    path = _conversation_path(workspace, conversation_id)
    with _WRITE_LOCK:
        conversation = _read(path)
        if conversation is None:
            return None
        if automatic and conversation.get("title_source") == "user":
            return None
        conversation["title"] = clean
        conversation["title_source"] = "automatic" if automatic else "user"
        conversation["updated_at"] = _now()
        _write(path, conversation)
        return {"conversation_id": conversation_id, "title": clean}


def _summarize_title(workspace: Path | str, conversation_id: str, message: str,
                     provider: str = "") -> None:
    """Generate a short title from the first user turn in a background thread."""

    fallback = _title_from(message)
    title = fallback
    try:
        from partner.adapters import direct_api

        answer = direct_api.chat(
            '根据首条消息提炼简短的主题词组，保留具体对象与任务，使用消息的语言。'
            '只返回 JSON 对象 {"title":"标题"}，标题最多12个字。省略问候、请求套话和解释。\n'
            + json.dumps({"first_message": str(message)[:1200]}, ensure_ascii=False),
            max_tokens=256, temperature=0.0, purpose="title",
            timeout=25, provider=provider,
        )
        raw = str(answer or "").strip()
        if raw.startswith("```json") and raw.endswith("```"):
            raw = raw[7:-3].strip()
        payload = json.loads(raw)
        clean = payload.get("title") if isinstance(payload, dict) else None
        if isinstance(clean, str) and 0 < len(clean.strip()) <= 12 and "\n" not in clean:
            title = clean.strip()
    except Exception:  # noqa: BLE001 - title generation must not break chat
        title = fallback
    update_title(workspace, conversation_id, title, automatic=True)


# ---------------------------------------------------------------------------
# persistence
# ---------------------------------------------------------------------------
def _read(path: Path) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("chat: unreadable conversation %s", path, exc_info=True)
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        return None
    payload.setdefault("conversation_id", path.stem)
    payload.setdefault("title", "新对话")
    payload.setdefault("created_at", "")
    payload.setdefault("updated_at", payload.get("created_at") or "")
    return payload


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(data, encoding="utf-8")
        os.replace(tmp, path)
        _SUMMARY_CACHE.clear()
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# public read helpers
# ---------------------------------------------------------------------------
def _age_seconds(ts: object) -> float:
    try:
        value = str(ts or "").strip()
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - moment).total_seconds()
    except (TypeError, ValueError):
        return 0.0


def _recover_stale(conversation: dict) -> bool:
    """Mark abandoned ``thinking`` replies as failed (e.g. web restart)."""
    changed = False
    for message in conversation.get("messages") or []:
        if message.get("role") != "assistant" or message.get("status") != "thinking":
            continue
        conv_id = str(conversation.get("conversation_id") or "")
        if conv_id in _ACTIVE:
            continue
        if _age_seconds(message.get("ts")) < STALE_THINKING_SECONDS:
            continue
        message["text"] = "回答生成中断（服务已重启），请重新提问。"
        message["status"] = "error"
        message["ts"] = _now()
        changed = True
    if changed:
        conversation["updated_at"] = _now()
    return changed


def consume_evolution_notifications(workspace: Path | str, conversation_id: str) -> None:
    """Append queued self-evolution results to their originating conversation."""

    folder = Path(workspace).expanduser() / "state" / "evolution" / "notifications"
    if not folder.is_dir() or not valid_conversation_id(conversation_id):
        return
    for path in sorted(folder.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            path.unlink(missing_ok=True)
            continue
        if str(payload.get("conversation_id") or "") != conversation_id:
            continue
        append_assistant_message(
            workspace=workspace, conversation_id=conversation_id,
            text=str(payload.get("text") or "自进化任务已结束。"),
            status="done",
            extra={"kind": "evolution", "queue_id": payload.get("queue_id") or "",
                   "job_id": payload.get("job_id") or "",
                   "production_effective": bool(payload.get("production_effective"))},
        )
        path.unlink(missing_ok=True)


def get_conversation(workspace: Path | str, conversation_id: str) -> dict | None:
    if not valid_conversation_id(conversation_id):
        return None
    consume_evolution_notifications(workspace, conversation_id)
    path = _conversation_path(workspace, conversation_id)
    with _WRITE_LOCK:
        conversation = _read(path)
        if conversation is None:
            return None
        if _recover_stale(conversation):
            _write(path, conversation)
        _repair_machine_json_bubble(workspace, conversation)
        project_continuation_messages(workspace, conversation)
        return conversation


def _repair_machine_json_bubble(workspace: Path | str, conversation: dict) -> None:
    """Display-time repair for a finalized work bubble corrupted by a projection bug.

    Storage stays append-only; only the returned projection is repaired when a
    finished work bubble's text is raw JSON and the job has a real delivery
    message.  New writes never take this path.
    """

    from partner.web import turn

    for message in conversation.get("messages") or []:
        if message.get("role") != "assistant":
            continue
        extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
        if not extra.get("finalized") or str(extra.get("kind") or "") != "work":
            continue
        text = str(message.get("text") or "").strip()
        machine = text.startswith(("{", "["))
        if not machine:
            machine = bool(re.match(r"^工作[^\n]{0,120}\n\s*[\{\[]", text))
        if not machine:
            continue
        job_id = str(extra.get("job_id") or "").strip()
        if not job_id:
            continue
        try:
            result = turn.work_result(Path(workspace), job_id)
            corrected = turn.compose_work_text(result)
        except Exception:  # noqa: BLE001 - projection must never break history
            continue
        if corrected and not corrected.strip().startswith(("{", "[")):
            message["text"] = corrected
            repaired = dict(extra)
            repaired["projection_repaired"] = True
            message["extra"] = repaired


def append_assistant_message(*, workspace: Path | str, conversation_id: str,
                             text: str, status: str = "done",
                             extra: dict | None = None) -> dict | None:
    """Append one assistant message to an existing conversation (atomic)."""

    if not valid_conversation_id(conversation_id):
        return None
    path = _conversation_path(workspace, conversation_id)
    with _WRITE_LOCK:
        conversation = _read(path)
        if conversation is None:
            return None
        message = {
            "message_id": _message_id(),
            "role": "assistant",
            "text": str(text or ""),
            "ts": _now(),
            "status": str(status or "done"),
            "extra": dict(extra or {}),
        }
        conversation.setdefault("messages", []).append(message)
        conversation["updated_at"] = _now()
        _write(path, conversation)
    return message


def project_continuation_messages(workspace: Path | str, conversation: dict) -> None:
    """Append continuation-job results as an in-memory display projection."""

    conversation_id = str(conversation.get("conversation_id") or "")
    if not conversation_id:
        return
    try:
        from partner.runtime.continuation_outbox import rows as outbox_rows
    except Exception:  # noqa: BLE001
        return
    from partner.web import turn

    existing = set()
    for message in conversation.get("messages") or []:
        extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
        if extra.get("job_id"):
            existing.add(str(extra.get("job_id")))
    for row in outbox_rows(workspace, conversation_id, limit=50):
        job_id = str(row.get("job_id") or "")
        if not job_id or job_id in existing:
            continue
        try:
            result = turn.work_result(Path(workspace), job_id)
            text = turn.compose_work_text(result)
            event_rows = turn._event_rows(Path(workspace), job_id)
        except Exception:  # noqa: BLE001 - display projection is best-effort
            continue
        steps = [{
            "ts": str(event.get("at") or ""),
            "label": turn._event_label(str(event.get("event_type") or "")),
            "detail": str(event.get("event_type") or ""),
            "status": ("failed" if str(event.get("status") or "").lower() in {"failed", "error"}
                       else "ok"),
        } for event in event_rows]
        conversation.setdefault("messages", []).append({
            "message_id": f"cont_{job_id}",
            "role": "assistant",
            "text": text,
            "ts": str(row.get("at") or ""),
            "status": "done" if str(result.get("status")) == "completed" else "error",
            "extra": {"kind": "work", "job_id": job_id,
                      "artifacts": result.get("artifacts") or [],
                      "presentation": result.get("presentation") or {},
                      "steps": steps[-40:],
                      "progress": {"status": str(result.get("status") or ""),
                                   "current_event_id": "",
                                   "completed_events": len(event_rows)},
                      "elapsed_seconds": result.get("elapsed_seconds"),
                      "finalized": True, "continuation": True,
                      "projected_from_outbox": True},
        })
        existing.add(job_id)


def _normalise_steps(raw: object) -> list[dict]:
    steps: list[dict] = []
    if not isinstance(raw, list):
        return steps
    for item in raw:
        if not isinstance(item, dict):
            continue
        steps.append({
            "ts": str(item.get("ts") or ""),
            "label": str(item.get("label") or ""),
            "detail": str(item.get("detail") or "")[:WORK_STEP_DETAIL_LIMIT],
            "raw_detail": str(item.get("raw_detail") or "")[:240],
            "status": str(item.get("status") or "ok"),
        })
    return steps


def _normalise_progress(raw: object) -> dict:
    value = raw if isinstance(raw, dict) else {}
    try:
        completed = int(value.get("completed_events") or 0)
    except (TypeError, ValueError):
        completed = 0
    return {
        "current_event_id": str(value.get("current_event_id") or ""),
        "completed_events": max(0, completed),
        "status": str(value.get("status") or ""),
    }


def _normalise_extra(message: dict) -> dict:
    """Stable shape for the bubble extra, tolerating legacy/partial records."""
    raw = message.get("extra")
    raw = raw if isinstance(raw, dict) else {}
    elapsed = raw.get("elapsed_seconds")
    if elapsed is None:
        elapsed_value: float | None = None
    else:
        try:
            elapsed_value = round(float(elapsed), 1)
        except (TypeError, ValueError):
            elapsed_value = None
    artifacts = raw.get("artifacts")
    attachments = raw.get("attachments")
    cua = raw.get("cua")
    return {
        "kind": str(raw.get("kind") or ""),
        "job_id": str(raw.get("job_id") or ""),
        "flow_type": str(raw.get("flow_type") or ""),
        "route": str(raw.get("route") or ""),
        "protocol_version": raw.get("protocol_version", 0),
        "model": str(raw.get("model") or ""),
        "elapsed_seconds": elapsed_value,
        "steps": _normalise_steps(raw.get("steps")),
        "artifacts": [dict(item) for item in artifacts if isinstance(item, dict)]
        if isinstance(artifacts, list) else [],
        "presentation": dict(raw.get("presentation"))
        if isinstance(raw.get("presentation"), dict) else {},
        "progress": _normalise_progress(raw.get("progress")),
        # User-uploaded files attached to a bubble (images render inline).
        "attachments": [dict(item) for item in attachments if isinstance(item, dict)]
        if isinstance(attachments, list) else [],
        # Computer-use trace attached to the bubble that requested the actions.
        "cua": dict(cua) if isinstance(cua, dict) else {},
    }


def public_messages(conversation: dict, *, workspace: Path | str | None = None,
                    jobs: object = None, flow_states: object = None) -> list[dict]:
    """Return compatibility rows plus the unified ``bubble`` projection.

    Record-layer fields stay at the top level for old clients; the canonical
    BubbleView (``partner.web.bubble_view``) is always recomputed read-time so
    historical messages and new messages share one display contract.
    """
    from partner.web import bubble_view

    out = []
    for message in conversation.get("messages") or []:
        extra = _normalise_extra(message)
        row = {
            "message_id": str(message.get("message_id") or ""),
            "role": "assistant" if message.get("role") == "assistant" else "user",
            "text": str(message.get("text") or ""),
            "ts": str(message.get("ts") or ""),
            "status": str(message.get("status") or "done"),
            # Every message carries the bubble fields, so the UI can render old
            # conversations written before the append-only step model existed.
            "extra": extra,
        }
        # Legacy top-level aliases kept for older frontend builds.
        for key in ("kind", "job_id", "artifacts", "progress"):
            value = extra.get(key)
            if value:
                row[key] = value
        out.append(row)
    projected = bubble_view.project_conversation(
        conversation, workspace=workspace, jobs=jobs, flow_states=flow_states)
    for row, bubble in zip(out, projected.get("messages") or []):
        row["bubble"] = bubble
    return out


_EVOLUTION_PHASE_LABELS = (
    ("candidate", "正在生成候选改动"),
    ("critic", "正在审查候选"),
    ("isolate", "正在隔离验证"),
    ("baseline", "正在记录基线"),
    ("candidate_run", "正在运行候选"),
    ("compare", "正在比较结果"),
    ("tests", "正在生成/运行测试"),
    ("freeze", "正在冻结验收"),
    ("design", "正在设计改动"),
    ("collect", "正在收集证据"),
    ("audit", "正在审查"),
    ("decision", "正在判断结果"),
    ("apply", "正在写入生产"),
    ("runtime", "正在运行验证"),
    ("promote", "正在收尾"),
    ("recover", "正在恢复"),
)


def _evolution_phase(workspace: Path, entry: dict) -> str:
    job_id = str(entry.get("job_id") or "")
    current = ""
    updated = str(entry.get("started_at") or entry.get("at") or "")
    if job_id:
        try:
            job = json.loads((Path(workspace) / "state/application/jobs" /
                              f"{job_id}.json").read_text(encoding="utf-8"))
            current = str(job.get("current_event_id") or "")
            updated = str(job.get("updated_at") or updated)
        except (OSError, ValueError):
            pass
    phase = "等待调度"
    for needle, label in _EVOLUTION_PHASE_LABELS:
        if needle in current.lower():
            phase = label
            break
    when = ""
    try:
        from datetime import datetime

        when = datetime.fromisoformat(updated.replace("Z", "+00:00")).astimezone().strftime("%m月%d日 %H:%M")
    except (ValueError, TypeError):
        when = updated[:16]
    return f"{phase} · 最后进展 {when}" if when else phase


def project_evolution_queue(workspace: Path | str, conversation: dict) -> None:
    """Project self-evolution queue state into the originating conversation.

    The chat bubble for a conversation-triggered self-evolution must stay
    pending while the queue is queued/running, and must have a visible terminal
    message even if the original work bubble already finished.  This projection
    is read-only and is recomputed on every conversation GET.
    """

    conversation_id = str(conversation.get("conversation_id") or "")
    if not conversation_id:
        conversation["_evolution_pending"] = False
        return
    try:
        from partner.evolution.queue import conversation_entries

        entries = conversation_entries(workspace, conversation_id)
    except Exception:  # noqa: BLE001 - projection is best-effort
        conversation["_evolution_pending"] = False
        return
    if not entries:
        conversation["_evolution_pending"] = False
        return
    messages = conversation.get("messages") or []
    known = {str((m.get("extra") or {}).get("queue_id") or "") for m in messages
             if isinstance(m.get("extra"), dict)}
    active = [row for row in entries if str(row.get("status") or "") in {"queued", "running"}]
    if active:
        row = active[-1]
        queue_id = str(row.get("id") or "")
        if queue_id not in known:
            phase = ("自进化排队中" if row.get("status") == "queued"
                     else "自进化正在执行")
            progress = _evolution_phase(workspace, row)
            messages.append({
                "message_id": "evo_" + queue_id,
                "role": "assistant",
                "text": f"{phase}：{progress}\n{str(row.get('text') or '')[:200]}",
                "ts": row.get("started_at") or row.get("at") or _now(),
                "status": "running",
                "extra": {"kind": "evolution", "queue_id": queue_id,
                          "pending": True},
            })
        conversation["_evolution_pending"] = True
        return
    latest = entries[-1]
    queue_id = str(latest.get("id") or "")
    if queue_id in known:
        conversation["_evolution_pending"] = False
        return
    summary = str(latest.get("summary") or "自进化任务已结束。")
    outcome = "未完成" if str(latest.get("status")) == "failed" else "已完成"
    messages.append({
        "message_id": "evo_" + (queue_id or _message_id()),
        "role": "assistant",
        "text": f"自进化{outcome}。{summary}" if outcome == "未完成" else f"自进化已完成。{summary}",
        "ts": _now(),
        "status": "done",
        "extra": {"kind": "evolution", "queue_id": queue_id,
                  "production_effective": bool(latest.get("production_effective"))},
    })
    conversation["_evolution_pending"] = False


def public_conversation(conversation: dict, *, workspace: Path | str | None = None,
                        jobs: object = None, flow_states: object = None) -> dict:
    from partner.web.bubble_view import BUBBLE_SCHEMA_VERSION

    return {
        "conversation_id": str(conversation.get("conversation_id") or ""),
        "title": str(conversation.get("title") or ""),
        "created_at": str(conversation.get("created_at") or ""),
        "updated_at": str(conversation.get("updated_at") or ""),
        "bubble_schema_version": BUBBLE_SCHEMA_VERSION,
        "messages": public_messages(conversation, workspace=workspace,
                                    jobs=jobs, flow_states=flow_states),
        "pending_evolution": bool(conversation.get("_evolution_pending")),
    }


def _conversation_summaries(workspace: Path | str) -> list[dict]:
    root = conversations_root(workspace)
    if not root.is_dir():
        return []
    cache_key = str(root)
    cached = _SUMMARY_CACHE.get(cache_key)
    if cached is not None and time.monotonic() - cached[0] < _SUMMARY_CACHE_TTL_SECONDS:
        return [dict(row) for row in cached[1]]
    rows: list[dict] = []
    from partner.evolution.queue import conversation_statuses

    evolution = conversation_statuses(workspace)
    for path in sorted(root.glob("conv_*.json"), key=lambda entry: entry.name):
        if not valid_conversation_id(path.stem):
            continue
        # Reads are lock-free: _write publishes with os.replace(), so a reader
        # sees either the old or the new file, never a torn one.  Holding the
        # write lock here serialised every sidebar refresh behind writers.
        conversation = _read(path)
        if conversation is None:
            continue
        messages = conversation.get("messages") or []
        last_text = ""
        for message in reversed(messages):
            if message.get("role") == "user":
                last_text = str(message.get("text") or "")
                break
        if not last_text and messages:
            last_text = str(messages[-1].get("text") or "")
        status = "idle"
        artifact_count = 0
        last_job_id = ""
        last_elapsed = None
        for message in reversed(messages):
            if message.get("role") != "assistant":
                continue
            extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
            artifact_count += len(extra.get("artifacts") or [])
            last_job_id = str(extra.get("job_id") or last_job_id)
            last_elapsed = extra.get("elapsed_seconds", last_elapsed)
            msg_status = str(message.get("status") or "").lower()
            progress = extra.get("progress") if isinstance(extra.get("progress"), dict) else {}
            progress_status = str((progress or {}).get("status") or "").lower()
            if msg_status in {"running", "thinking"} or progress_status in {"running", "queued", "dispatched"}:
                status = "running"
                break
            if msg_status in {"error", "failed"} or progress_status in {"failed", "blocked"}:
                status = "error"
                break
            status = "done"
            break
        if evolution.get(path.stem, {}).get("status") in {"queued", "running"}:
            status = "running"
        last_activity = next((m.get("ts") for m in reversed(messages) if m.get("ts")), None)
        rows.append({
            "conversation_id": str(conversation.get("conversation_id") or path.stem),
            "last_activity_at": last_activity or conversation.get("updated_at"),
            "title": str(conversation.get("title") or "新对话"),
            "created_at": str(conversation.get("created_at") or ""),
            "updated_at": str(conversation.get("updated_at") or ""),
            "last_message": last_text,
            "status": status,
            "artifact_count": artifact_count,
            "last_job_id": last_job_id,
            "last_elapsed": last_elapsed,
        })
    rows.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
    _SUMMARY_CACHE[cache_key] = (time.monotonic(), rows)
    return [dict(row) for row in rows]


def conversation_page(workspace: Path | str, *, limit: int = 50,
                      offset: int = 0) -> dict:
    """One page of conversation summaries; no total cap, callers page on scroll."""

    rows = _conversation_summaries(workspace)
    total = len(rows)
    start = max(0, int(offset))
    size = max(1, min(int(limit), 200))
    page = rows[start:start + size]
    return {"conversations": page, "total": total, "offset": start,
            "limit": size, "has_more": start + len(page) < total}


def list_conversations(workspace: Path | str, limit: int = 50,
                       offset: int = 0) -> list[dict]:
    return conversation_page(workspace, limit=limit, offset=offset)["conversations"]


# ---------------------------------------------------------------------------
# writing turns
# ---------------------------------------------------------------------------
def post_message(*, workspace: Path | str, conversation_id: str, text: str,
                 provider: str = "", auto_route: bool = False) -> dict:
    """Append a user turn, schedule the reply, return immediately."""
    message = str(text or "").strip()
    if not message:
        raise ValueError("message is required")
    conversation_id = str(conversation_id or "").strip()
    if conversation_id and not valid_conversation_id(conversation_id):
        raise ValueError("invalid conversation_id")

    is_new = False
    with _WRITE_LOCK:
        if conversation_id:
            path = _conversation_path(workspace, conversation_id)
            conversation = _read(path)
            if conversation is None:
                conversation = _new_conversation(workspace, conversation_id, message)
                is_new = True
        else:
            conversation_id = new_conversation_id()
            path = _conversation_path(workspace, conversation_id)
            conversation = _new_conversation(workspace, conversation_id, message)
            is_new = True
        now = _now()
        user_turn = {
            "message_id": _message_id(), "role": "user", "text": message,
            "ts": now, "status": "done",
        }
        reply_turn = {
            "message_id": _message_id(), "role": "assistant", "text": "",
            "ts": now, "status": "thinking",
        }
        conversation["messages"].append(user_turn)
        conversation["messages"].append(reply_turn)
        conversation["updated_at"] = now
        _write(path, conversation)

    thread = threading.Thread(
        target=_reply_worker,
        args=(str(Path(workspace).expanduser().resolve()), conversation_id,
              reply_turn["message_id"], str(provider or ""), bool(auto_route)),
        name=f"chat-reply-{conversation_id}",
        daemon=True,
    )
    _ACTIVE[conversation_id] = thread
    thread.start()
    if is_new:
        threading.Thread(
            target=_summarize_title,
            args=(str(Path(workspace).expanduser().resolve()), conversation_id, message,
                  str(provider or "")),
            name=f"chat-title-{conversation_id}", daemon=True,
        ).start()
    return {
        "conversation_id": conversation_id,
        "message_id": reply_turn["message_id"],
        "status": "thinking",
    }


def post_pending_message(*, workspace: Path | str, conversation_id: str,
                         text: str) -> dict:
    """Append a user turn and a pending assistant bubble; no reply worker.

    The unified entry path creates a Job instead of answering in-process: the
    assistant bubble is filled by the job monitor when the decision/flow ends.
    """
    message = str(text or "").strip()
    if not message:
        raise ValueError("message is required")
    conversation_id = str(conversation_id or "").strip()
    if conversation_id and not valid_conversation_id(conversation_id):
        raise ValueError("invalid conversation_id")

    is_new = False
    with _WRITE_LOCK:
        if conversation_id:
            path = _conversation_path(workspace, conversation_id)
            conversation = _read(path)
            if conversation is None:
                conversation = _new_conversation(workspace, conversation_id, message)
                is_new = True
        else:
            conversation_id = new_conversation_id()
            path = _conversation_path(workspace, conversation_id)
            conversation = _new_conversation(workspace, conversation_id, message)
            is_new = True
        now = _now()
        user_turn = {
            "message_id": _message_id(), "role": "user", "text": message,
            "ts": now, "status": "done",
        }
        reply_turn = {
            "message_id": _message_id(), "role": "assistant", "text": "",
            "ts": now, "status": "thinking",
        }
        conversation["messages"].append(user_turn)
        conversation["messages"].append(reply_turn)
        conversation["updated_at"] = now
        _write(path, conversation)
    if is_new:
        threading.Thread(
            target=_summarize_title,
            args=(str(Path(workspace).expanduser().resolve()), conversation_id, message),
            name=f"chat-title-{conversation_id}", daemon=True,
        ).start()
    return {
        "conversation_id": conversation_id,
        "message_id": reply_turn["message_id"],
        "user_message_id": user_turn["message_id"],
        "status": "thinking",
    }


def _new_conversation(workspace: Path | str, conversation_id: str, message: str) -> dict:
    now = _now()
    return {
        "conversation_id": conversation_id,
        "title": _title_from(message),
        "created_at": now,
        "updated_at": now,
        "messages": [],
    }


def _build_prompt(conversation: dict, auto_route: bool = False) -> str:
    turns: list[str] = []
    history = [m for m in conversation.get("messages") or []
               if m.get("role") in {"user", "assistant"}
               and m.get("status") != "thinking"
               and str(m.get("text") or "").strip()]
    for message in history[-MAX_HISTORY_MESSAGES:]:
        speaker = "用户" if message.get("role") == "user" else "助手"
        turns.append(f"{speaker}：{str(message.get('text') or '').strip()}")
    lines = [
        f"系统：{SYSTEM_PROMPT}",
        "以下是对话记录，请针对用户最新一条消息，用中文直接给出回答。",
        "",
    ]
    lines.extend(turns)
    lines.append("")
    if auto_route:
        lines.append(f"系统：{ROUTER_INSTRUCTION}")
        lines.append("")
    lines.append("助手：")
    return "\n".join(lines)


def _last_user_text(conversation: dict) -> str:
    for message in reversed(conversation.get("messages") or []):
        if message.get("role") == "user":
            return str(message.get("text") or "").strip()
    return ""


def _reply_worker(workspace: str, conversation_id: str, message_id: str,
                  provider: str = "", auto_route: bool = False) -> None:
    try:
        conversation = get_conversation(workspace, conversation_id)
        if not conversation:
            return
        prompt = _build_prompt(conversation, auto_route=auto_route)
        # Imported inside the worker so tests can monkeypatch
        # ``partner.adapters.direct_api.chat`` and so the web process never
        # pays the import cost on a request thread.
        from partner.adapters import direct_api
        answer = direct_api.chat(
            prompt,
            max_tokens=MAX_REPLY_TOKENS,
            purpose="chat",
            provider=str(provider or ""),
            workspace=workspace,
        )
        answer_text = str(answer or "").strip()
        if auto_route and is_work_marker(answer_text):
            starter = _WORK_STARTER
            if starter is not None:
                try:
                    starter(workspace, conversation_id, message_id,
                            _last_user_text(conversation))
                except Exception:  # noqa: BLE001 - job submission failure
                    logger.exception("chat: work starter failed for %s", conversation_id)
                    _finish(workspace, conversation_id, message_id,
                            "抱歉，这个任务没能启动，请稍后重试。", "error")
                return
        if auto_route and _DIRECT_ANSWERER is not None:
            # /api/turn: the router said "direct", so answer through the
            # AgentLoop + session log (the answerer writes the bubble itself).
            _DIRECT_ANSWERER(workspace, conversation_id, message_id,
                             _last_user_text(conversation), str(provider or ""))
            return
        if answer_text:
            _finish(workspace, conversation_id, message_id, answer_text, "done")
        else:
            _finish(workspace, conversation_id, message_id,
                    "抱歉，这次没能生成回答（模型调用失败或超时），请稍后重试。", "error")
    except Exception:  # noqa: BLE001 - a reply failure must never kill the web process
        logger.exception("chat: reply worker failed for %s", conversation_id)
        try:
            _finish(workspace, conversation_id, message_id,
                    "抱歉，回答生成失败，请稍后重试。", "error")
        except Exception:  # noqa: BLE001
            logger.exception("chat: failed to record reply error for %s", conversation_id)
    finally:
        _ACTIVE.pop(conversation_id, None)


def _finish(workspace: str, conversation_id: str, message_id: str,
            text: str, status: str) -> None:
    path = _conversation_path(workspace, conversation_id)
    with _WRITE_LOCK:
        conversation = _read(path)
        if conversation is None:
            return
        changed = False
        for message in conversation.get("messages") or []:
            if message.get("message_id") != message_id:
                continue
            message["text"] = str(text or "")
            message["status"] = status
            message["ts"] = _now()
            changed = True
            break
        if not changed:
            return
        conversation["updated_at"] = _now()
        _write(path, conversation)


def finish_message(workspace: Path | str, conversation_id: str, message_id: str,
                   text: str, status: str = "done") -> None:
    """Write the final text/status of one reply slot (AgentLoop answer path)."""
    _finish(workspace, conversation_id, message_id, text, status)


def set_session_id(workspace: Path | str, conversation_id: str,
                   session_id: str) -> dict | None:
    """Attach an AgentLoop session id to a conversation (idempotent)."""
    path = _conversation_path(workspace, conversation_id)
    with _WRITE_LOCK:
        conversation = _read(path)
        if conversation is None:
            return None
        conversation["session_id"] = str(session_id or "")
        conversation["updated_at"] = _now()
        _write(path, conversation)
        return conversation


def append_exchange(*, workspace: Path | str, conversation_id: str,
                    user_text: str, assistant_text: str,
                    assistant_status: str = "done",
                    assistant_extra: dict | None = None) -> dict:
    """Append one user turn plus an already-resolved assistant turn.

    Used by the work path: the assistant bubble is created immediately with
    ``kind="work"`` metadata and rewritten later when the job finishes.
    """
    message = str(user_text or "").strip()
    if not message:
        raise ValueError("message is required")
    conversation_id = str(conversation_id or "").strip()
    if conversation_id and not valid_conversation_id(conversation_id):
        raise ValueError("invalid conversation_id")
    with _WRITE_LOCK:
        if conversation_id:
            path = _conversation_path(workspace, conversation_id)
            conversation = _read(path)
            if conversation is None:
                conversation = _new_conversation(workspace, conversation_id, message)
        else:
            conversation_id = new_conversation_id()
            path = _conversation_path(workspace, conversation_id)
            conversation = _new_conversation(workspace, conversation_id, message)
        now = _now()
        user_turn = {
            "message_id": _message_id(), "role": "user", "text": message,
            "ts": now, "status": "done",
        }
        reply_turn = {
            "message_id": _message_id(), "role": "assistant",
            "text": str(assistant_text or ""), "ts": now,
            "status": str(assistant_status or "done"),
        }
        if isinstance(assistant_extra, dict) and assistant_extra:
            reply_turn["extra"] = dict(assistant_extra)
        conversation["messages"].append(user_turn)
        conversation["messages"].append(reply_turn)
        conversation["updated_at"] = now
        _write(path, conversation)
    return {
        "conversation_id": conversation_id,
        "message_id": reply_turn["message_id"],
        "status": reply_turn["status"],
    }


def update_message(*, workspace: Path | str, conversation_id: str,
                   message_id: str, text: str | None = None,
                   status: str | None = None,
                   extra: dict | None = None) -> dict | None:
    """Rewrite one assistant message in place (idempotent; returns public row)."""
    if not valid_conversation_id(conversation_id):
        return None
    path = _conversation_path(workspace, conversation_id)
    with _WRITE_LOCK:
        conversation = _read(path)
        if conversation is None:
            return None
        found = None
        for message in conversation.get("messages") or []:
            if message.get("message_id") != message_id:
                continue
            if text is not None:
                message["text"] = str(text)
            if status is not None:
                message["status"] = str(status)
            if isinstance(extra, dict):
                merged = dict(message.get("extra") or {})
                merged.update(extra)
                message["extra"] = merged
            message["ts"] = _now()
            found = message
            break
        if found is None:
            return None
        conversation["updated_at"] = _now()
        _write(path, conversation)
    public = public_messages({"messages": [found]}, workspace=workspace)[0]
    return public


def _mutate_message(workspace: Path | str, conversation_id: str, message_id: str,
                    mutator) -> dict | None:
    """Read-modify-write one message atomically; returns its public row."""
    if not valid_conversation_id(conversation_id):
        return None
    path = _conversation_path(workspace, conversation_id)
    with _WRITE_LOCK:
        conversation = _read(path)
        if conversation is None:
            return None
        found = None
        for message in conversation.get("messages") or []:
            if message.get("message_id") == message_id:
                found = message
                break
        if found is None:
            return None
        if mutator(found) is False:
            return None
        conversation["updated_at"] = _now()
        _write(path, conversation)
    return public_messages({"messages": [found]}, workspace=workspace)[0]


def append_step(*, workspace: Path | str, conversation_id: str, message_id: str,
                label: str, detail: str, status: str = "ok",
                event_id: str = "", raw_detail: str = "", kind: str = "",
                limit: int = WORK_STEP_LIMIT) -> dict | None:
    """Append one step to a work bubble.  Never touches ``text``.

    ``event_id`` (optional) makes the append idempotent: an event that was
    already turned into a step is skipped, so restarting the monitor after a
    web restart does not duplicate steps.
    """
    seen_event = str(event_id or "")

    def _mutate(message: dict) -> bool:
        extra = dict(message.get("extra") or {})
        steps = list(extra.get("steps") or []) if isinstance(extra.get("steps"), list) else []
        if seen_event:
            for existing in steps:
                if isinstance(existing, dict) and \
                        str(existing.get("event_id") or "") == seen_event:
                    return False
        step = {
            "ts": _now(),
            "label": str(label or "")[:24],
            "detail": str(detail or "")[:WORK_STEP_DETAIL_LIMIT],
            "status": str(status or "ok"),
        }
        if raw_detail:
            step["raw_detail"] = str(raw_detail)[:240]
        if kind:
            step["kind"] = str(kind)[:24]
        if seen_event:
            step["event_id"] = seen_event
        steps.append(step)
        if limit and len(steps) > int(limit):
            steps = steps[-int(limit):]
        extra["steps"] = steps
        message["extra"] = extra
        return True

    return _mutate_message(workspace, conversation_id, message_id, _mutate)


def update_work_progress(*, workspace: Path | str, conversation_id: str,
                         message_id: str, progress: dict | None = None,
                         elapsed_seconds: float | None = None) -> dict | None:
    """Update progress/elapsed on a work bubble in place (text untouched)."""

    def _mutate(message: dict) -> bool:
        extra = dict(message.get("extra") or {})
        if isinstance(progress, dict) and progress:
            merged = dict(extra.get("progress") or {})
            merged.update({key: value for key, value in progress.items()
                           if value is not None})
            extra["progress"] = merged
        if elapsed_seconds is not None:
            try:
                extra["elapsed_seconds"] = round(float(elapsed_seconds), 1)
            except (TypeError, ValueError):
                pass
        message["extra"] = extra
        return True

    return _mutate_message(workspace, conversation_id, message_id, _mutate)


def find_message(workspace: Path | str, conversation_id: str,
                 message_id: str) -> dict | None:
    if not valid_conversation_id(conversation_id):
        return None
    conversation = get_conversation(workspace, conversation_id)
    if not conversation:
        return None
    for message in conversation.get("messages") or []:
        if message.get("message_id") == message_id:
            return message
    return None


def has_active_reply(conversation_id: str) -> bool:
    return str(conversation_id or "") in _ACTIVE


def join_active_replies(timeout: float = 10.0) -> None:
    """Best-effort join of in-flight reply threads (shutdown / tests)."""
    with _WRITE_LOCK:
        threads = list(_ACTIVE.values())
    for thread in threads:
        thread.join(timeout=timeout)


__all__ = [
    "SYSTEM_PROMPT", "MAX_REPLY_TOKENS", "WORK_MARKER", "ROUTER_INSTRUCTION",
    "new_conversation_id", "valid_conversation_id", "get_conversation",
    "conversation_page", "list_conversations", "post_message", "post_pending_message",
    "public_conversation",
    "public_messages", "append_exchange", "update_message", "find_message",
    "append_step", "update_work_progress", "WORK_STEP_LIMIT",
    "set_work_starter", "set_direct_answerer", "is_work_marker",
    "finish_message", "set_session_id",
    "join_active_replies", "has_active_reply", "conversations_root",
]
