"""Session event model for the append-only session log (schema v1).

The machine-readable contract is ``partner/spec/schemas/session_event.schema.json``
and the human-readable one is ``docs/spec/session_log.md``.  This module is
deliberately dependency-free (standard library only) so the projection layer,
migration tests and the web layer can all import it cheaply.

Layout of one event line in ``session.v1.jsonl``::

    {"v": 1, "seq": 1, "ts": "...", "session_id": "sess_...",
     "turn_id": null, "actor": "system", "parent_seq": 0,
     "type": "session/created", "data": {...}}

``turn_id`` / ``actor`` / ``parent_seq`` are optional; :meth:`SessionEvent.to_dict`
omits them when they are ``None`` (the schema has ``additionalProperties: false``
and types them as strings/integer, so ``null`` must not be emitted).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = 1

#: Event types, identical to the ``enum`` of the JSON schema.
EVENT_TYPES = frozenset(
    {
        "session/created",
        "session/title",
        "turn/started",
        "turn/ended",
        "message/user",
        "message/assistant",
        "work/started",
        "work/step",
        "work/result",
        "tool/call",
        "tool/result",
        "component/registered",
        "component/error",
        "error",
        # Legacy Job run-log rows migrated into the session log (one event per
        # row; the original fields are preserved under ``data``).
        "job/event",
        # Capability seam events: policy/observability only, never model-visible.
        "cap/fs/write-intent",
        "cap/shell/pre-execute",
        "cap/llm/request",
    }
)

#: Allowed ``actor`` values (schema enum).
ACTORS = frozenset({"user", "assistant", "worker", "system", "component"})

REQUIRED_FIELDS = ("v", "seq", "ts", "session_id", "type", "data")
OPTIONAL_FIELDS = ("turn_id", "actor", "parent_seq")
ALL_FIELDS = REQUIRED_FIELDS + OPTIONAL_FIELDS

_SESSION_ID_RE = re.compile(r"^sess_[a-z0-9]{6,32}$")
_TURN_ID_RE = re.compile(r"^turn_[a-z0-9]{6,32}$")

#: Assistant message statuses understood by the projection layer.
MESSAGE_STATUSES = frozenset({"thinking", "done", "error"})

#: Terminal assistant statuses: nothing may update the message afterwards.
TERMINAL_STATUSES = frozenset({"done", "error"})


def utc_now_iso() -> str:
    """Return the current UTC time as an ISO-8601 string with millisecond precision."""
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def is_int(value: Any) -> bool:
    """True for real integers (``bool`` is a subclass of ``int`` and is rejected)."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_iso_timestamp(value: Any) -> bool:
    """True when ``value`` is a parseable ISO-8601 timestamp string."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or "T" not in text:
        return False
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


@dataclass
class SessionEvent:
    """One immutable-by-convention session event (a line of the jsonl log)."""

    v: int = SCHEMA_VERSION
    seq: int = 0
    ts: str = ""
    session_id: str = ""
    turn_id: Optional[str] = None
    actor: str = "system"
    parent_seq: Optional[int] = None
    type: str = ""
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serialise to a schema-valid dict (``None`` optionals are omitted)."""
        out: Dict[str, Any] = {
            "v": self.v,
            "seq": self.seq,
            "ts": self.ts,
            "session_id": self.session_id,
            "type": self.type,
            "data": dict(self.data),
        }
        if self.turn_id is not None:
            out["turn_id"] = self.turn_id
        if self.actor is not None:
            out["actor"] = self.actor
        if self.parent_seq is not None:
            out["parent_seq"] = self.parent_seq
        return out

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SessionEvent":
        """Build an event from a dict; unknown keys are ignored."""
        if not isinstance(data, dict):
            raise TypeError("session event must be a dict, got %r" % (type(data).__name__,))
        raw_data = data.get("data")
        return cls(
            v=data.get("v", SCHEMA_VERSION),
            seq=data.get("seq", 0),
            ts=data.get("ts", ""),
            session_id=data.get("session_id", ""),
            turn_id=data.get("turn_id"),
            actor=data.get("actor", "system"),
            parent_seq=data.get("parent_seq"),
            type=data.get("type", ""),
            data=dict(raw_data) if isinstance(raw_data, dict) else {},
        )


def new_event(
    session_id: str,
    seq: int,
    type: str,
    data: Optional[Dict[str, Any]] = None,
    *,
    actor: str = "system",
    ts: Optional[str] = None,
    turn_id: Optional[str] = None,
    parent_seq: Optional[int] = None,
) -> SessionEvent:
    """Construct a :class:`SessionEvent`, defaulting ``ts`` to ``now`` in UTC."""
    return SessionEvent(
        v=SCHEMA_VERSION,
        seq=seq,
        ts=ts or utc_now_iso(),
        session_id=session_id,
        turn_id=turn_id,
        actor=actor,
        parent_seq=parent_seq,
        type=type,
        data=dict(data or {}),
    )


def validate_event(data: Any) -> List[str]:
    """Validate one event dict against the v1 schema contract.

    Returns a list of human-readable error strings (empty list == valid).
    No exception is raised, no I/O is done, no third-party library is used.
    """
    errors: List[str] = []
    if not isinstance(data, dict):
        return ["event must be a JSON object"]

    for name in REQUIRED_FIELDS:
        if name not in data:
            errors.append("missing required field: %s" % name)

    unknown = sorted(set(data) - set(ALL_FIELDS))
    if unknown:
        errors.append("unknown field(s): %s" % ", ".join(unknown))

    if "v" in data:
        if not is_int(data["v"]):
            errors.append("v must be an integer")
        elif data["v"] != SCHEMA_VERSION:
            errors.append("unsupported schema version: %r" % (data["v"],))

    if "seq" in data:
        if not is_int(data["seq"]) or data["seq"] < 1:
            errors.append("seq must be an integer >= 1")

    if "ts" in data and not is_iso_timestamp(data["ts"]):
        errors.append("ts must be an ISO-8601 timestamp")

    if "session_id" in data:
        value = data["session_id"]
        if not isinstance(value, str) or not _SESSION_ID_RE.match(value):
            errors.append("session_id must match ^sess_[a-z0-9]{6,32}$")

    if "type" in data:
        value = data["type"]
        if not isinstance(value, str) or value not in EVENT_TYPES:
            errors.append("unknown event type: %r" % (value,))

    if "data" in data and not isinstance(data["data"], dict):
        errors.append("data must be a JSON object")

    if "turn_id" in data and data["turn_id"] is not None:
        value = data["turn_id"]
        if not isinstance(value, str) or not _TURN_ID_RE.match(value):
            errors.append("turn_id must match ^turn_[a-z0-9]{6,32}$")

    if "actor" in data and data["actor"] is not None:
        value = data["actor"]
        if not isinstance(value, str) or value not in ACTORS:
            errors.append("unknown actor: %r" % (value,))

    if "parent_seq" in data and data["parent_seq"] is not None:
        value = data["parent_seq"]
        if not is_int(value) or value < 0:
            errors.append("parent_seq must be an integer >= 0")

    return errors
