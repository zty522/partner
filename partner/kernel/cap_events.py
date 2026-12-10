"""Capability seam events (cap.*): policy/observability, never model-visible.

Three event families (DoD G4):

* ``cap/fs/write-intent``   -- a tool is about to change files;
* ``cap/shell/pre-execute`` -- a tool is about to run a process/command;
* ``cap/llm/request``       -- a model request is about to be issued.

They are appended to the session log for audit and RSI read paths, and the
model-history projection ignores them by construction (only message/* types are
model-visible).  Emission is best-effort: a broken log never breaks the call.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List

CAP_EVENT_TYPES = frozenset({
    "cap/fs/write-intent",
    "cap/shell/pre-execute",
    "cap/llm/request",
})

_SENSITIVE_KEY_RE = re.compile(
    r"(api[-_]?key|access[-_]?key|secret|token|password|passwd|credential|cookie|authorization)",
    re.IGNORECASE,
)


def redact_cap_payload(value: Any, *, depth: int = 0) -> Any:
    """Keep cap payloads bounded and secret-free (they are audit data)."""
    if depth > 4:
        return "[truncated]"
    if isinstance(value, dict):
        result: Dict[str, Any] = {}
        for key, item in value.items():
            if _SENSITIVE_KEY_RE.search(str(key)):
                result[str(key)] = "***"
            else:
                result[str(key)] = redact_cap_payload(item, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [redact_cap_payload(item, depth=depth + 1) for item in value[:50]]
    if isinstance(value, str):
        return value[:500]
    return value


def emit(session_log: Any, event_type: str, payload: Dict[str, Any],
         *, actor: str = "system") -> bool:
    """Append one cap event; returns False when unavailable/invalid."""
    if event_type not in CAP_EVENT_TYPES:
        raise ValueError(f"unknown cap event type: {event_type!r}")
    append = getattr(session_log, "append", None)
    if not callable(append):
        return False
    data = redact_cap_payload(dict(payload or {}))
    try:
        append(event_type, data, actor=actor)
        return True
    except TypeError:
        try:
            append(event_type, data)
            return True
        except Exception:  # noqa: BLE001 - audit is best effort
            return False
    except Exception:  # noqa: BLE001
        return False


def cap_events(events: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [event for event in events or []
            if isinstance(event, dict) and str(event.get("type")) in CAP_EVENT_TYPES]


__all__ = ["CAP_EVENT_TYPES", "cap_events", "emit", "redact_cap_payload"]
