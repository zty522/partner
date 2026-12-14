"""Direct-answer path backed by :class:`~partner.agent.loop.AgentLoop` + session log.

The web conversation file (``<workspace>/conversations/conv_*.json``) stays the
frontend contract: ``GET /api/chat/<conv>`` responds exactly as before and
``POST /api/turn`` keeps its ``{conversation_id, message_id, status}`` shape.
What changes is where the answer comes from:

* one ``AgentLoop`` turn produces the answer (LLM seam + tool pipeline +
  append-only session log);
* the assistant bubble written back into the conversation file is taken from the
  ``chat_bubbles`` projection of that session, so the event log is the source of
  truth for direct answers;
* old conversations are upgraded lazily: on their first direct turn a session is
  created and the messages that already exist are replayed into it as
  ``message/user`` / ``message/assistant`` events (history only, no model call).

Tools run through the normal ``ToolPipeline``; the web chat path installs no
approval handler, so write/execute tools are denied (expected: chat answers
read-only questions and says so when it cannot act).
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from partner.agent.loop import AgentLoop, DEFAULT_SYSTEM_PROMPT, run_turn_sync
from partner.llm.seam import build_provider
from partner.session.log import SessionLog
from partner.session.projection import chat_bubbles
from partner.tools.builtin import builtin_tools
from partner.tools.hooks import PathGuard, ReadOnlyGuard
from partner.tools.pipeline import ToolPipeline
from partner.tools.registry import ToolRegistry

logger = logging.getLogger("partner.web.chat_loop")

SESSION_TITLE_FALLBACK = "对话"
FALLBACK_ERROR_TEXT = "抱歉，这次没能生成回答（模型调用失败或超时），请稍后重试。"

#: Serialises the session upgrade/backfill of one process.  The session log
#: itself is append-safe across threads/processes; this lock only stops two
#: simultaneous first turns from replayed history twice.
_SESSION_LOCK = threading.Lock()


def _chat_store():
    """Lazy import (``partner.web.chat`` has no import-time dependency on us)."""
    from partner.web import chat as chat_store

    return chat_store


# ---------------------------------------------------------------------------
# read-only view
# ---------------------------------------------------------------------------
def conversation_events(workspace: Path | str, conversation_id: str) -> Dict[str, Any]:
    """Return ``{conversation_id, session_id, events}`` for one conversation.

    A conversation that was never answered through the loop has no session yet:
    it reports an empty event list instead of an error.  ``LookupError`` is
    raised when the conversation itself does not exist (the route maps it to
    404, matching ``GET /api/chat/<conv>``).
    """
    chat = _chat_store()
    ws = Path(workspace)
    conversation = chat.get_conversation(ws, conversation_id)
    if conversation is None:
        raise LookupError(f"conversation not found: {conversation_id}")
    session_id = str(conversation.get("session_id") or "").strip()
    if not session_id:
        return {"conversation_id": conversation_id, "session_id": "", "events": []}
    try:
        events = SessionLog.open(ws, session_id).events()
    except Exception:  # noqa: BLE001 - a debug view must never break the API
        logger.exception("chat_loop: unreadable session %s", session_id)
        return {
            "conversation_id": conversation_id,
            "session_id": session_id,
            "events": [],
            "error": "session unreadable",
        }
    return {"conversation_id": conversation_id, "session_id": session_id,
            "events": events}


# ---------------------------------------------------------------------------
# session lifecycle
# ---------------------------------------------------------------------------
def _pending_slot(messages: List[Dict[str, Any]]) -> int:
    """Index of the ``thinking`` assistant placeholder (``len`` when absent)."""
    for index, message in enumerate(messages):
        if message.get("role") == "assistant" and message.get("status") == "thinking":
            return index
    return len(messages)


def _backfill_history(session: SessionLog, messages: List[Dict[str, Any]]) -> int:
    """Replay finished conversation messages as session events (history only)."""
    appended = 0
    for message in messages:
        message_id = str(message.get("message_id") or "")
        text = str(message.get("text") or "")
        if not message_id or not text:
            continue
        role = str(message.get("role") or "")
        if role == "user":
            session.append(
                "message/user",
                {"message_id": message_id, "text": text},
                actor="user",
            )
            appended += 1
        elif role == "assistant":
            status = str(message.get("status") or "done")
            if status not in {"done", "error"}:
                continue
            data: Dict[str, Any] = {
                "message_id": message_id,
                "text": text,
                "status": status,
            }
            extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
            model = str(extra.get("model") or "")
            if model:
                data["model"] = model
            session.append("message/assistant", data, actor="assistant")
            appended += 1
    return appended


def ensure_session(workspace: Path | str, conversation_id: str,
                   conversation: Optional[Dict[str, Any]] = None) -> Tuple[SessionLog, Dict[str, Any]]:
    """Return the conversation's session, creating + backfilling it on first use.

    The ``session_id`` is persisted on the conversation JSON so a conversation
    keeps the same session across turns and web restarts.
    """
    chat = _chat_store()
    ws = Path(workspace)
    if conversation is None:
        conversation = chat.get_conversation(ws, conversation_id)
    if conversation is None:
        raise LookupError(f"conversation not found: {conversation_id}")

    with _SESSION_LOCK:
        session_id = str(conversation.get("session_id") or "").strip()
        if session_id:
            try:
                return SessionLog.open(ws, session_id), conversation
            except Exception:  # noqa: BLE001 - broken pointer: rebuild the log
                logger.warning(
                    "chat_loop: conversation %s points at unreadable session %s,"
                    " creating a new one", conversation_id, session_id,
                )
        title = str(conversation.get("title") or "").strip() or SESSION_TITLE_FALLBACK
        session = SessionLog.create(ws, title=title)
        messages = list(conversation.get("messages") or [])
        history = messages[:_pending_slot(messages)]
        # The AgentLoop records the current user message itself; never replay it.
        if history and history[-1].get("role") == "user":
            history = history[:-1]
        _backfill_history(session, history)
        chat.set_session_id(ws, conversation_id, session.session_id)
        conversation["session_id"] = session.session_id
        return session, conversation


# ---------------------------------------------------------------------------
# the AgentLoop turn
# ---------------------------------------------------------------------------
def _run_agent_turn(session: SessionLog, workspace: Path, provider: str,
                    user_text: str):
    """Build all three seams (LLM, tools, session) and run one synchronous turn."""
    llm = build_provider(workspace, str(provider or ""))
    registry = ToolRegistry()
    registry.register_many(builtin_tools(workspace, allow_workflow_run=True))
    from partner.cua.registration import register_cua_tool
    register_cua_tool(registry, workspace)
    from partner.cua.approval import wrap_approval_provider
    approval = wrap_approval_provider(
        workspace, None,
        model_fingerprint=str(getattr(llm, "model", "") or "unknown"))
    pipeline = ToolPipeline(
        registry,
        session_log=session,
        hooks=[PathGuard(workspace), ReadOnlyGuard()],
        approval=approval,
    )
    loop = AgentLoop(
        llm,
        pipeline,
        session,
        workspace=str(workspace),
        system_prompt=DEFAULT_SYSTEM_PROMPT,
    )
    return run_turn_sync(loop, user_text)


def _projected_answer(session: SessionLog, result) -> Tuple[str, str]:
    """Read the final answer bubble from the session projection.

    Falls back to the ``TurnResult`` when the log cannot be projected (for
    example an append failure swallowed by the loop), so a bubble is never lost.
    """
    fallback_status = "done" if result.status == "done" else "error"
    try:
        bubbles = chat_bubbles(session.events())
    except Exception:  # noqa: BLE001 - projection failure must not lose the answer
        logger.exception("chat_loop: cannot project session %s", session.session_id)
        return str(result.text or ""), fallback_status
    last = None
    for bubble in reversed(bubbles):
        if bubble.get("role") == "assistant" and bubble.get("kind") == "message":
            last = bubble
            break
    if last is None or str(last.get("text") or "") != str(result.text or ""):
        return str(result.text or ""), fallback_status
    status = "done" if last.get("status") == "done" else "error"
    return str(last.get("text") or ""), status


def answer_direct_turn(workspace: Path | str, conversation_id: str, message_id: str,
                       user_text: str, provider: str = "") -> Dict[str, Any]:
    """Answer one auto-routed direct turn and write the bubble back.

    Runs in the chat reply worker thread.  Never raises: every failure is
    recorded as an ``error`` bubble.
    """
    chat = _chat_store()
    ws = Path(workspace)
    session_id = ""
    text = FALLBACK_ERROR_TEXT
    status = "error"
    try:
        conversation = chat.get_conversation(ws, conversation_id)
        session, _conversation = ensure_session(ws, conversation_id, conversation)
        session_id = session.session_id
        result = _run_agent_turn(session, ws, str(provider or ""),
                                 str(user_text or "").strip())
        text, status = _projected_answer(session, result)
        if not str(text or "").strip():
            text, status = FALLBACK_ERROR_TEXT, "error"
    except Exception:  # noqa: BLE001 - a reply failure must never kill the worker
        logger.exception("chat_loop: direct answer failed for %s", conversation_id)
    try:
        chat.finish_message(ws, conversation_id, message_id, text, status)
    except Exception:  # noqa: BLE001 - storage failure is logged, not raised
        logger.exception("chat_loop: cannot record answer for %s", conversation_id)
    return {
        "conversation_id": conversation_id,
        "message_id": message_id,
        "session_id": session_id,
        "text": text,
        "status": status,
    }


__all__ = [
    "SESSION_TITLE_FALLBACK",
    "FALLBACK_ERROR_TEXT",
    "answer_direct_turn",
    "conversation_events",
    "ensure_session",
]
