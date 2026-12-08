"""Session log v1: append-only events plus pure projections.

Public surface (documented in ``docs/spec/session_log.md``)::

    from partner.session import SessionLog, SessionError, chat_bubbles

    log = SessionLog.create(workspace, title="新会话")
    log.append("message/user", {"message_id": "msg_1", "text": "你好"}, actor="user")
    bubbles = chat_bubbles(log.events())
"""
from __future__ import annotations

from .errors import (
    ERR_SESSION_CORRUPT,
    ERR_SESSION_NOT_FOUND,
    ERR_SESSION_SCHEMA,
    ERROR_CODES,
    SessionError,
)
from .events import (
    ACTORS,
    EVENT_TYPES,
    MESSAGE_STATUSES,
    SCHEMA_VERSION,
    TERMINAL_STATUSES,
    SessionEvent,
    is_int,
    is_iso_timestamp,
    new_event,
    utc_now_iso,
    validate_event,
)
from .log import SessionLog
from .migrate import CURRENT_VERSION, SUPPORTED_VERSIONS, migrate_events
from .projection import (
    BUBBLE_FIELDS,
    chat_bubbles,
    model_messages,
    session_summary,
    work_timeline,
)

__all__ = [
    # errors
    "SessionError",
    "ERROR_CODES",
    "ERR_SESSION_CORRUPT",
    "ERR_SESSION_NOT_FOUND",
    "ERR_SESSION_SCHEMA",
    # events
    "SessionEvent",
    "new_event",
    "validate_event",
    "utc_now_iso",
    "is_int",
    "is_iso_timestamp",
    "EVENT_TYPES",
    "ACTORS",
    "MESSAGE_STATUSES",
    "TERMINAL_STATUSES",
    "SCHEMA_VERSION",
    # log
    "SessionLog",
    # migration
    "CURRENT_VERSION",
    "SUPPORTED_VERSIONS",
    "migrate_events",
    # projections
    "BUBBLE_FIELDS",
    "chat_bubbles",
    "model_messages",
    "work_timeline",
    "session_summary",
]
