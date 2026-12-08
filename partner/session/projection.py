"""Pure projections of the session event log.

Nothing in this module touches the filesystem: every function takes the event
dicts read from a session log (``SessionLog.events()``) and returns plain Python
data.  The web layer, the model-history builder and the trace view are all
expected to be built on top of these functions instead of duplicating rules.

Contract locked by ``tests/test_session_log.py``:

* ``chat_bubbles``: one bubble per ``message_id``, in first-seen ``seq`` order;
  later ``message/assistant`` events update the same bubble, final state wins;
  ``work/step`` goes to the bubble's ``steps``; ``work/result`` fills the
  terminal text/status/artifacts/elapsed_seconds;
* an assistant update after a terminal (``done``/``error``) state is corruption
  and raises ``SessionError(ERR_SESSION_CORRUPT)``;
* ``model_messages`` only exposes user messages and *completed* assistant
  messages (never a ``thinking`` draft or a duplicate terminal state).
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from .errors import ERR_SESSION_CORRUPT, SessionError
from .events import TERMINAL_STATUSES

#: Exact output contract of :func:`chat_bubbles`.
BUBBLE_FIELDS = (
    "message_id",
    "role",
    "kind",
    "text",
    "status",
    "ts",
    "steps",
    "artifacts",
    "job_id",
    "elapsed_seconds",
)


def _normalize(events: Iterable[Any]) -> List[Dict[str, Any]]:
    """Accept dicts or ``SessionEvent`` objects and sort them by ``seq``."""
    normalized: List[Dict[str, Any]] = []
    for item in events or []:
        if isinstance(item, dict):
            normalized.append(item)
        elif hasattr(item, "to_dict"):
            normalized.append(item.to_dict())
        else:
            raise TypeError(
                "session events must be dicts or SessionEvent, got %r"
                % (type(item).__name__,)
            )
    normalized.sort(key=lambda event: int(event.get("seq") or 0))
    return normalized


def _new_bubble(
    message_id: str, *, role: str, kind: str, ts: Optional[str]
) -> Dict[str, Any]:
    return {
        "message_id": message_id,
        "role": role,
        "kind": kind,
        "text": None,
        "status": None,
        "ts": ts,
        "steps": [],
        "artifacts": [],
        "job_id": None,
        "elapsed_seconds": None,
    }


def _ensure_bubble(
    bubbles: Dict[str, Dict[str, Any]],
    message_id: str,
    *,
    role: str,
    kind: str,
    ts: Optional[str],
) -> Dict[str, Any]:
    bubble = bubbles.get(message_id)
    if bubble is None:
        bubble = _new_bubble(message_id, role=role, kind=kind, ts=ts)
        bubbles[message_id] = bubble
    return bubble


def _step(event: Dict[str, Any], data: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "ts": data.get("at") or event.get("ts"),
        "label": data.get("label"),
        "detail": data.get("detail"),
        "step": data.get("step"),
    }


def chat_bubbles(events: Iterable[Any]) -> List[Dict[str, Any]]:
    """Project chat bubbles from the event stream (pure, no I/O).

    Returns a list of ``{message_id, role, kind, text, status, ts, steps,
    artifacts, job_id, elapsed_seconds}`` dicts ordered by first-seen ``seq``.
    """
    bubbles: Dict[str, Dict[str, Any]] = {}
    terminal: Dict[str, str] = {}

    for event in _normalize(events):
        etype = event.get("type")
        data = event.get("data")
        if not isinstance(data, dict):
            data = {}
        ts = event.get("ts")

        if etype == "message/user":
            message_id = data.get("message_id")
            if not message_id:
                continue
            bubble = _ensure_bubble(
                bubbles, message_id, role="user", kind="message", ts=ts
            )
            bubble["text"] = data.get("text")
            bubble["status"] = "done"
            bubble["ts"] = ts

        elif etype == "message/assistant":
            message_id = data.get("message_id")
            if not message_id:
                continue
            if message_id in terminal:
                raise SessionError(
                    ERR_SESSION_CORRUPT,
                    "message %s received another assistant update after terminal "
                    "status %r" % (message_id, terminal[message_id]),
                )
            bubble = _ensure_bubble(
                bubbles, message_id, role="assistant", kind="message", ts=ts
            )
            if data.get("text") is not None:
                bubble["text"] = data.get("text")
            status = data.get("status") or "done"
            bubble["status"] = status
            bubble["ts"] = ts
            if status in TERMINAL_STATUSES:
                terminal[message_id] = status

        elif etype == "work/started":
            message_id = data.get("message_id")
            if not message_id:
                continue
            bubble = _ensure_bubble(
                bubbles, message_id, role="assistant", kind="work", ts=ts
            )
            bubble["kind"] = "work"
            bubble["ts"] = ts
            if data.get("job_id") is not None:
                bubble["job_id"] = data.get("job_id")
            if bubble["status"] is None:
                bubble["status"] = "working"

        elif etype == "work/step":
            message_id = data.get("message_id")
            if not message_id:
                continue
            bubble = _ensure_bubble(
                bubbles, message_id, role="assistant", kind="work", ts=ts
            )
            bubble["kind"] = "work"
            bubble["ts"] = ts
            if data.get("job_id") is not None:
                bubble["job_id"] = data.get("job_id")
            bubble["steps"].append(_step(event, data))

        elif etype == "work/result":
            message_id = data.get("message_id")
            if not message_id:
                continue
            bubble = _ensure_bubble(
                bubbles, message_id, role="assistant", kind="work", ts=ts
            )
            bubble["kind"] = "work"
            bubble["ts"] = ts
            if data.get("job_id") is not None:
                bubble["job_id"] = data.get("job_id")
            if data.get("status") is not None:
                bubble["status"] = data.get("status")
            # The terminal text of a work bubble is written exactly once here:
            # explicit ``text`` wins, otherwise the human ``summary``.
            text = data.get("text")
            if text is None:
                text = data.get("summary")
            if text is not None:
                bubble["text"] = text
            artifacts = data.get("artifacts")
            if isinstance(artifacts, list):
                bubble["artifacts"] = list(artifacts)
            if data.get("elapsed_seconds") is not None:
                bubble["elapsed_seconds"] = data.get("elapsed_seconds")

    return list(bubbles.values())


def model_messages(events: Iterable[Any]) -> List[Dict[str, Any]]:
    """Project the LLM-visible history: user messages + completed assistant ones.

    ``thinking`` drafts, ``working`` bubbles and duplicate terminal updates never
    reach the model.  Corruption (an update after a terminal state) propagates as
    ``SessionError(ERR_SESSION_CORRUPT)`` via :func:`chat_bubbles`.
    """
    messages: List[Dict[str, Any]] = []
    for bubble in chat_bubbles(events):
        role = bubble.get("role")
        if role == "user":
            messages.append({"role": "user", "content": bubble.get("text") or ""})
        elif role == "assistant" and bubble.get("status") == "done":
            messages.append(
                {"role": "assistant", "content": bubble.get("text") or ""}
            )
    return messages


def work_timeline(events: Iterable[Any], job_id: str) -> List[Dict[str, Any]]:
    """Return the ordered step trace of one work job (pure, no I/O)."""
    steps: List[Dict[str, Any]] = []
    for event in _normalize(events):
        if event.get("type") != "work/step":
            continue
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        if data.get("job_id") != job_id:
            continue
        steps.append(_step(event, data))
    return steps


def session_summary(events: Iterable[Any]) -> Dict[str, Any]:
    """Small summary used by the session list: title / last message / counts."""
    title = ""
    last_message: Optional[str] = None
    updated_at: Optional[str] = None
    message_ids: List[str] = []

    for event in _normalize(events):
        etype = event.get("type")
        data = event.get("data")
        if not isinstance(data, dict):
            data = {}
        if event.get("ts"):
            updated_at = event.get("ts")

        if etype == "session/created":
            if data.get("title"):
                title = data.get("title")
        elif etype == "session/title":
            title = data.get("title") or ""
        elif etype == "message/user":
            message_id = data.get("message_id")
            if message_id:
                message_ids.append(message_id)
            if data.get("text") is not None:
                last_message = data.get("text")
        elif etype == "message/assistant":
            message_id = data.get("message_id")
            if message_id:
                message_ids.append(message_id)
            if data.get("text") is not None:
                last_message = data.get("text")
        elif etype == "work/result":
            text = data.get("summary")
            if text is None:
                text = data.get("text")
            if text is not None:
                last_message = text

    return {
        "title": title,
        "last_message": last_message,
        "updated_at": updated_at,
        "message_count": len(dict.fromkeys(message_ids)),
    }
