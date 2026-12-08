"""Tool-call approval gates for write / execute tools (web console).

Flow
----
``POST /api/agent/turn`` runs the agent loop synchronously inside one Flask
request thread.  When the pipeline reaches a tool whose descriptor sets
``requires_approval=True`` (``fs_write``, ``shell_exec``) it calls
``ApprovalProvider.request(call)``; that registers a pending record and then
**blocks that request thread** until a human decides on the web page.  Another
Flask request (``GET /api/agent/approvals`` / ``POST /api/agent/approvals/<id>``)
settles the decision, which wakes the blocked waiter through a
``threading.Event``.  Read-only tools never reach this code: the pipeline only
asks when ``descriptor.requires_approval`` (or a policy hook says ``ask``).

Concurrency
-----------
Flask's threaded server gives every request its own thread, so blocking the turn
thread is acceptable: the poll / decide requests keep being served while the
turn waits.  Record state is shared *process-wide* per state file -- every
``ApprovalStore`` built for the same workspace delegates to one shared
``_SharedState``.  That sharing is deliberate: a per-request instance could not
set the waiting thread's ``Event`` and the decision would only be discovered by
polling the JSON file.  The JSON file
(``<workspace>/state/web/approvals.json``) is the durable audit trail and is
rewritten atomically (tmp file + ``os.replace``) on every change.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

_log = logging.getLogger("partner.web.approvals")

#: Records kept in the JSON audit trail (pending ones are never dropped).
_MAX_RECORDS = 500
#: Clip argument strings so one big tool argument cannot bloat the card / file.
_MAX_ARG_STRING = 240
#: Clip the single-line preview shown on the approval card.
_MAX_PREVIEW = 600

_SENSITIVE_KEY_RE = re.compile(
    r"(api[-_]?key|access[-_]?key|secret|token|password|passwd|credential|cookie|authorization)",
    re.IGNORECASE,
)


def _now() -> float:
    return time.time()


def _state_path(workspace: Any) -> Path:
    return Path(workspace).expanduser().resolve() / "state" / "web" / "approvals.json"


def _atomic_write_json(path: Path, payload: Any) -> None:
    """Write ``payload`` as JSON atomically (same-directory tmp + os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _redact(value: Any, depth: int = 0) -> Any:
    """Redact secret-looking keys and clip long strings for the audit trail."""
    if depth > 6:
        return "…"
    if isinstance(value, Mapping):
        out: Dict[Any, Any] = {}
        for key, item in value.items():
            if _SENSITIVE_KEY_RE.search(str(key)):
                out[str(key)] = "***"
            else:
                out[str(key)] = _redact(item, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact(item, depth + 1) for item in value]
    if isinstance(value, str):
        if len(value) <= _MAX_ARG_STRING:
            return value
        return value[:_MAX_ARG_STRING] + f"…(clipped, {len(value)} chars)"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return repr(value)[:200]


def _summarize_arguments(arguments: Any) -> Dict[str, Any]:
    redacted = _redact(arguments if isinstance(arguments, Mapping) else {})
    return redacted if isinstance(redacted, dict) else {}


def _preview(arguments: Mapping[str, Any]) -> str:
    try:
        raw = json.dumps(arguments, ensure_ascii=False, separators=(", ", ": "))
    except (TypeError, ValueError):
        raw = repr(arguments)
    return raw if len(raw) <= _MAX_PREVIEW else raw[:_MAX_PREVIEW] + "…"


def _call_field(call: Any, *names: str) -> str:
    for name in names:
        value = getattr(call, name, None)
        if value is None and isinstance(call, Mapping):
            value = call.get(name)
        if value:
            return str(value)
    return ""


# ---------------------------------------------------------------------------
# Shared per-workspace state
# ---------------------------------------------------------------------------


class _SharedState:
    """In-process records/events for one ``approvals.json`` path."""

    __slots__ = ("path", "lock", "records", "events", "loaded")

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.RLock()
        self.records: Dict[str, Dict[str, Any]] = {}
        self.events: Dict[str, threading.Event] = {}
        self.loaded = False


_SHARED: Dict[str, _SharedState] = {}
_SHARED_LOCK = threading.Lock()


def reset_shared_state(workspace: Any = None) -> None:
    """Drop cached in-process state (tests / hot reload).

    The next ``ApprovalStore`` for that workspace re-reads ``approvals.json``,
    which is exactly how a fresh process starts up.
    """
    with _SHARED_LOCK:
        if workspace is None:
            _SHARED.clear()
        else:
            _SHARED.pop(str(_state_path(workspace)), None)


class ApprovalStore:
    """Durable queue of one-shot tool-call decisions.

    All instances built for the same workspace share records/Events; the JSON
    file is loaded lazily on first use and rewritten atomically on every change.
    """

    def __init__(self, workspace: Any, *, default_timeout: float = 120.0) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.default_timeout = float(default_timeout)
        self._path = _state_path(workspace)
        with _SHARED_LOCK:
            state = _SHARED.get(str(self._path))
            if state is None:
                state = _SharedState(self._path)
                _SHARED[str(self._path)] = state
        self._state = state
        self._ensure_loaded()

    # -- internals ----------------------------------------------------------

    def _ensure_loaded(self) -> None:
        state = self._state
        if state.loaded:
            return
        with state.lock:
            if state.loaded:
                return
            self._load_locked()
            state.loaded = True

    def _load_locked(self) -> None:
        state = self._state
        path = state.path
        if not path.exists():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            _log.warning("approvals: cannot read %s (%s); starting empty", path, exc)
            try:
                path.replace(path.with_suffix(path.suffix + ".corrupt"))
            except OSError:
                pass
            return
        rows = payload.get("approvals") if isinstance(payload, Mapping) else payload
        changed = False
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            approval_id = str(row.get("approval_id") or "")
            if not approval_id:
                continue
            row.setdefault("tool", "unknown")
            row.setdefault("arguments", {})
            row.setdefault("preview", _preview(row.get("arguments") or {}))
            row.setdefault("created_at", _now())
            row.setdefault("expires_at", float(row["created_at"]) + self.default_timeout)
            row.setdefault("status", "pending")
            row.setdefault("decided_at", None)
            state.records[approval_id] = row
        if self._sweep_locked():
            changed = True
        if changed:
            self._persist_locked()

    def _event_locked(self, approval_id: str) -> threading.Event:
        event = self._state.events.get(approval_id)
        if event is None:
            event = threading.Event()
            self._state.events[approval_id] = event
        return event

    def _sweep_locked(self) -> bool:
        """Mark lapsed pending records ``expired``; return True when changed."""
        state = self._state
        now = _now()
        changed = False
        for record in state.records.values():
            if record.get("status") != "pending":
                continue
            try:
                expires_at = float(record.get("expires_at") or 0.0)
            except (TypeError, ValueError):
                expires_at = 0.0
            if expires_at and now >= expires_at:
                record["status"] = "expired"
                record["decided_at"] = now
                event = state.events.get(str(record.get("approval_id") or ""))
                if event is not None:
                    event.set()
                changed = True
        return changed

    def _persist_locked(self) -> None:
        state = self._state
        records = sorted(
            state.records.values(), key=lambda row: float(row.get("created_at") or 0.0)
        )
        if len(records) > _MAX_RECORDS:
            pending = [row for row in records if row.get("status") == "pending"][-_MAX_RECORDS:]
            decided = [row for row in records if row.get("status") != "pending"]
            budget = max(0, _MAX_RECORDS - len(pending))
            keep = pending + (decided[-budget:] if budget else [])
            state.records = {
                str(row.get("approval_id")): row
                for row in keep
                if row.get("approval_id")
            }
        payload = {
            "version": 1,
            "updated_at": _now(),
            "approvals": list(state.records.values()),
        }
        _atomic_write_json(state.path, payload)

    # -- public API ---------------------------------------------------------

    def create(self, tool_call: Any, *, timeout: Optional[float] = None) -> str:
        """Register a pending approval for ``tool_call``; return its id."""
        if timeout is None:
            timeout = self.default_timeout
        timeout = max(0.0, float(timeout))
        now = _now()
        approval_id = "ap_" + uuid.uuid4().hex[:12]
        arguments = self._arguments_of(tool_call)
        summary = _summarize_arguments(arguments)
        record: Dict[str, Any] = {
            "approval_id": approval_id,
            "tool": _call_field(tool_call, "name", "tool") or "unknown",
            "call_id": _call_field(tool_call, "call_id"),
            "turn_id": _call_field(tool_call, "turn_id"),
            "arguments": summary,
            "preview": _preview(summary),
            "created_at": now,
            "expires_at": now + timeout,
            "timeout_seconds": timeout,
            "status": "pending",
            "decided_at": None,
        }
        state = self._state
        with state.lock:
            self._sweep_locked()
            state.records[approval_id] = record
            self._event_locked(approval_id)
            self._persist_locked()
        _log.info("approval %s requested for %s", approval_id, record["tool"])
        return approval_id

    @staticmethod
    def _arguments_of(tool_call: Any) -> Any:
        if isinstance(tool_call, Mapping):
            return tool_call.get("arguments") or {}
        return getattr(tool_call, "arguments", None) or {}

    def get(self, approval_id: str) -> Optional[Dict[str, Any]]:
        state = self._state
        with state.lock:
            if self._sweep_locked():
                self._persist_locked()
            record = state.records.get(str(approval_id))
            return dict(record) if record is not None else None

    def list_pending(self) -> List[Dict[str, Any]]:
        state = self._state
        with state.lock:
            if self._sweep_locked():
                self._persist_locked()
            rows = [
                dict(record)
                for record in state.records.values()
                if record.get("status") == "pending"
            ]
        rows.sort(key=lambda row: float(row.get("created_at") or 0.0))
        return rows

    def wait(self, approval_id: str) -> bool:
        """Block until decided; ``True`` only for an approved decision.

        Times out at the record's ``expires_at``, marking it ``expired``.
        """
        approval_id = str(approval_id)
        state = self._state
        with state.lock:
            record = state.records.get(approval_id)
            if record is None:
                raise KeyError(approval_id)
            event = self._event_locked(approval_id)
            expires_at = float(record.get("expires_at") or 0.0)
            settled = record.get("status") != "pending"
        if not settled:
            while True:
                remaining = expires_at - _now()
                if remaining <= 0:
                    break
                if event.wait(remaining):
                    break
        with state.lock:
            record = state.records.get(approval_id)
            if record is None:
                return False
            if record.get("status") == "pending":
                record["status"] = "expired"
                record["decided_at"] = _now()
                self._persist_locked()
                _log.warning("approval %s expired", approval_id)
            return record.get("status") == "approved"

    def decide(self, approval_id: str, allow: bool) -> Dict[str, Any]:
        """Settle a pending record (``allow`` -> approved / denied); wake waiters."""
        approval_id = str(approval_id)
        state = self._state
        with state.lock:
            record = state.records.get(approval_id)
            if record is None:
                raise KeyError(approval_id)
            if record.get("status") == "pending":
                now = _now()
                try:
                    expired = now >= float(record.get("expires_at") or 0.0)
                except (TypeError, ValueError):
                    expired = False
                record["status"] = "expired" if expired else ("approved" if allow else "denied")
                record["decided_at"] = now
                self._persist_locked()
                _log.info("approval %s -> %s", approval_id, record["status"])
            event = state.events.get(approval_id)
            result = dict(record)
        if event is not None:
            event.set()
        return result


# ---------------------------------------------------------------------------
# Pipeline adapter
# ---------------------------------------------------------------------------


class ApprovalProvider:
    """Adapter for ``ToolPipeline(approval=...)`` (the pipeline calls ``.request``).

    Also callable (``provider(call)`` -> coroutine) so it can be used anywhere a
    plain callable approver is expected.  The blocking ``store.wait`` runs in a
    worker thread, keeping the event loop free while the human decides.
    """

    def __init__(self, store: ApprovalStore) -> None:
        self.store = store

    async def request(self, call: Any) -> bool:
        approval_id = self.store.create(call)
        return await asyncio.to_thread(self.store.wait, approval_id)

    def __call__(self, call: Any):
        return self.request(call)


def make_approval_provider(store: ApprovalStore) -> ApprovalProvider:
    """Build the ``ToolPipeline(approval=...)`` adapter for ``store``."""
    return ApprovalProvider(store)


__all__ = [
    "ApprovalProvider",
    "ApprovalStore",
    "make_approval_provider",
    "reset_shared_state",
]
