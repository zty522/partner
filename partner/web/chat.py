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
                   "status": "done"|"thinking"|"error"}]}

Writes are atomic (temp file + ``os.replace``) so a crash never leaves a
half-written conversation behind.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("partner.web.chat")

SYSTEM_PROMPT = "你是 Partner 研究助手，直接、诚实地回答，不确定就说不确定。"
MAX_REPLY_TOKENS = 2048
MAX_HISTORY_MESSAGES = 40
STALE_THINKING_SECONDS = 900.0
CONVERSATION_ID_RE = re.compile(r"^conv_[0-9a-f]{12}$")

_WRITE_LOCK = threading.RLock()
_ACTIVE: dict[str, threading.Thread] = {}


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
    return flat[:40] or "新对话"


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


def get_conversation(workspace: Path | str, conversation_id: str) -> dict | None:
    if not valid_conversation_id(conversation_id):
        return None
    path = _conversation_path(workspace, conversation_id)
    with _WRITE_LOCK:
        conversation = _read(path)
        if conversation is None:
            return None
        if _recover_stale(conversation):
            _write(path, conversation)
        return conversation


def public_messages(conversation: dict) -> list[dict]:
    out = []
    for message in conversation.get("messages") or []:
        out.append({
            "message_id": str(message.get("message_id") or ""),
            "role": "assistant" if message.get("role") == "assistant" else "user",
            "text": str(message.get("text") or ""),
            "ts": str(message.get("ts") or ""),
            "status": str(message.get("status") or "done"),
        })
    return out


def public_conversation(conversation: dict) -> dict:
    return {
        "conversation_id": str(conversation.get("conversation_id") or ""),
        "title": str(conversation.get("title") or ""),
        "created_at": str(conversation.get("created_at") or ""),
        "updated_at": str(conversation.get("updated_at") or ""),
        "messages": public_messages(conversation),
    }


def list_conversations(workspace: Path | str, limit: int = 50) -> list[dict]:
    root = conversations_root(workspace)
    rows: list[dict] = []
    if not root.is_dir():
        return rows
    for path in root.glob("conv_*.json"):
        if not valid_conversation_id(path.stem):
            continue
        with _WRITE_LOCK:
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
        rows.append({
            "conversation_id": str(conversation.get("conversation_id") or path.stem),
            "title": str(conversation.get("title") or "新对话"),
            "created_at": str(conversation.get("created_at") or ""),
            "updated_at": str(conversation.get("updated_at") or ""),
            "last_message": last_text,
        })
    rows.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
    return rows[: max(1, int(limit))]


# ---------------------------------------------------------------------------
# writing turns
# ---------------------------------------------------------------------------
def post_message(*, workspace: Path | str, conversation_id: str, text: str) -> dict:
    """Append a user turn, schedule the reply, return immediately."""
    message = str(text or "").strip()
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
            "message_id": _message_id(), "role": "assistant", "text": "",
            "ts": now, "status": "thinking",
        }
        conversation["messages"].append(user_turn)
        conversation["messages"].append(reply_turn)
        conversation["updated_at"] = now
        _write(path, conversation)

    thread = threading.Thread(
        target=_reply_worker,
        args=(str(Path(workspace).expanduser().resolve()), conversation_id, reply_turn["message_id"]),
        name=f"chat-reply-{conversation_id}",
        daemon=True,
    )
    _ACTIVE[conversation_id] = thread
    thread.start()
    return {
        "conversation_id": conversation_id,
        "message_id": reply_turn["message_id"],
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


def _build_prompt(conversation: dict) -> str:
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
    lines.append("助手：")
    return "\n".join(lines)


def _reply_worker(workspace: str, conversation_id: str, message_id: str) -> None:
    try:
        conversation = get_conversation(workspace, conversation_id)
        if not conversation:
            return
        prompt = _build_prompt(conversation)
        # Imported inside the worker so tests can monkeypatch
        # ``partner.adapters.direct_api.chat`` and so the web process never
        # pays the import cost on a request thread.
        from partner.adapters import direct_api
        answer = direct_api.chat(
            prompt,
            max_tokens=MAX_REPLY_TOKENS,
            purpose="chat",
            workspace=workspace,
        )
        answer_text = str(answer or "").strip()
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


def has_active_reply(conversation_id: str) -> bool:
    return str(conversation_id or "") in _ACTIVE


def join_active_replies(timeout: float = 10.0) -> None:
    """Best-effort join of in-flight reply threads (shutdown / tests)."""
    with _WRITE_LOCK:
        threads = list(_ACTIVE.values())
    for thread in threads:
        thread.join(timeout=timeout)


__all__ = [
    "SYSTEM_PROMPT", "MAX_REPLY_TOKENS", "new_conversation_id",
    "valid_conversation_id", "get_conversation", "list_conversations",
    "post_message", "public_conversation", "public_messages",
    "join_active_replies", "has_active_reply", "conversations_root",
]
