"""Append-only, hash-chained safety audit log.

The evolution ledger (``partner.evolution.ledger``) owns the governance /
self-evolution event chain; safety events are a separate product ledger, so
they get their own chain at ``<workspace>/state/safety/audit.jsonl`` using the
same construction (canonical JSON + ``prev_hash`` + SHA-256) plus a head anchor
that detects truncation / tail rewrites.

Honest limit: a local hash chain detects edits unless an attacker can rewrite
the whole chain AND the anchor.  Set ``PARTNER_SAFETY_ANCHOR_DIR`` to a
directory outside the workspace (and outside the attacker's write scope) to
make truncation/rewrite detectable.  The default anchor lives under
``<workspace>/state/safety/anchor/`` and is documented as a weaker, local
tamper-evidence measure.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

from . import secrets as _secrets

try:  # POSIX advisory lock; on Windows the in-process lock still applies.
    import fcntl as _fcntl
except Exception:  # pragma: no cover - Windows
    _fcntl = None  # type: ignore[assignment]

AUDIT_RELATIVE = "state/safety/audit.jsonl"
ANCHOR_RELATIVE = "state/safety/anchor"
ANCHOR_DIR_ENV = "PARTNER_SAFETY_ANCHOR_DIR"
SCHEMA_VERSION = 1
MAX_READ_LIMIT = 2000
_THREAD_LOCKS: dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock(path: Path) -> threading.RLock:
    key = str(path)
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def _file_lock(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    tlock = _thread_lock(lock_path)
    with tlock:
        handle = None
        if _fcntl is not None:
            try:
                handle = open(lock_path, "a+", encoding="utf-8")
                _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX)
            except OSError:
                if handle is not None:
                    try:
                        handle.close()
                    except OSError:
                        pass
                handle = None
        try:
            yield
        finally:
            if handle is not None:
                try:
                    _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    handle.close()
                except OSError:
                    pass


def audit_path(workspace: str | Path, *, relative: str = AUDIT_RELATIVE) -> Path:
    return Path(workspace).expanduser().resolve() / relative


def anchor_path(workspace: str | Path) -> Path:
    root = Path(workspace).expanduser().resolve()
    env = os.environ.get(ANCHOR_DIR_ENV, "").strip()
    base = Path(env).expanduser() if env else (root / ANCHOR_RELATIVE)
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
    return base / f"audit-head-{digest}.jsonl"


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _record_hash(record: Mapping[str, Any], prev_hash: str) -> str:
    body = {key: value for key, value in record.items() if key != "hash"}
    return hashlib.sha256((prev_hash + _canonical(body)).encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat()


def _clip_payload(value: Any, max_chars: int) -> Any:
    if isinstance(value, str):
        return value if len(value) <= max_chars else value[:max_chars] + f"…({len(value)} chars)"
    if isinstance(value, Mapping):
        return {str(k): _clip_payload(v, max_chars) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clip_payload(item, max_chars) for item in list(value)[:100]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:max_chars]


class AuditLog:
    """Append-only safety audit with hash chain + head anchor."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        relative: str = AUDIT_RELATIVE,
        max_field_chars: int = 400,
        redact: bool = True,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.path = audit_path(self.workspace, relative=relative)
        self.anchor_path = anchor_path(self.workspace)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.max_field_chars = int(max_field_chars)
        self.redact = bool(redact)
        self._thread_lock = _thread_lock(self.path)

    # -- write --------------------------------------------------------------

    def append(
        self,
        event_type: str,
        *,
        actor: str = "system",
        principal: str = "",
        subject_id: str = "",
        payload: Mapping[str, Any] | None = None,
        workspace: str | Path | None = None,
    ) -> dict[str, Any]:
        event = str(event_type or "").strip()
        if not event:
            raise ValueError("event_type is required")
        raw_payload = dict(payload or {})
        safe_payload = (
            _secrets.redact_mapping(raw_payload, workspace=workspace or self.workspace,
                                    max_chars=self.max_field_chars)
            if self.redact else raw_payload
        )
        safe_payload = _clip_payload(safe_payload, self.max_field_chars)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _file_lock(self.lock_path):
            prev_hash, seq = self._tail_locked()
            record: dict[str, Any] = {
                "schema": SCHEMA_VERSION,
                "seq": seq,
                "ts": _now_iso(),
                "event_type": event,
                "actor": str(actor or "system")[:160],
                "principal": str(principal or "")[:160],
                "subject_id": str(subject_id or "")[:160],
                "payload": safe_payload,
                "prev_hash": prev_hash,
            }
            record["hash"] = _record_hash(record, prev_hash)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            self._append_anchor_locked(record)
        return record

    def _tail_locked(self) -> tuple[str, int]:
        if not self.path.exists():
            return "", 1
        last_hash = ""
        last_seq = 0
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        value = json.loads(line)
                    except ValueError:
                        # A corrupt tail line: chain can no longer be trusted;
                        # append after the previous good record (verification
                        # will report the corrupt line).
                        continue
                    if isinstance(value, dict):
                        last_hash = str(value.get("hash") or "")
                        seq = value.get("seq")
                        if isinstance(seq, int) and seq > last_seq:
                            last_seq = seq
        except OSError:
            return "", 1
        return last_hash, last_seq + 1

    def _append_anchor_locked(self, record: Mapping[str, Any]) -> None:
        try:
            self.anchor_path.parent.mkdir(parents=True, exist_ok=True)
            anchor = {
                "schema": 1,
                "seq": int(record.get("seq") or 0),
                "hash": str(record.get("hash") or ""),
                "at": _now_iso(),
            }
            with self.anchor_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(anchor, ensure_ascii=False, sort_keys=True) + "\n")
        except OSError as exc:  # pragma: no cover - depends on anchor dir perms
            self._record_anchor_failure(record, exc)

    def _record_anchor_failure(self, record: Mapping[str, Any], exc: OSError) -> None:
        try:
            path = self.workspace / "state" / "safety" / "anchor_failures.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "at": _now_iso(), "seq": record.get("seq"),
                    "hash": record.get("hash"), "error": f"{type(exc).__name__}: {exc}",
                }, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # -- read ---------------------------------------------------------------

    def _load_records(self) -> tuple[list[dict[str, Any]], list[str]]:
        records: list[dict[str, Any]] = []
        errors: list[str] = []
        if not self.path.exists():
            return records, errors
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return records, [f"audit unreadable: {type(exc).__name__}: {exc}"]
        for index, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError:
                errors.append(f"unreadable audit line {index}")
                continue
            if not isinstance(value, dict):
                errors.append(f"non-object audit line {index}")
                continue
            records.append(value)
        return records, errors

    def read(
        self,
        *,
        since_seq: int = 0,
        limit: int = 200,
        event_type_prefix: str = "",
        newest_first: bool = False,
    ) -> list[dict[str, Any]]:
        records, _errors = self._load_records()
        out: list[dict[str, Any]] = []
        for record in records:
            seq = record.get("seq", 0)
            if not isinstance(seq, int) or seq < int(since_seq):
                continue
            if event_type_prefix and not str(record.get("event_type") or "").startswith(event_type_prefix):
                continue
            out.append(record)
        if newest_first:
            out = list(reversed(out))
        limit = max(1, min(int(limit), MAX_READ_LIMIT))
        return out[-limit:] if not newest_first else out[:limit]

    def count(self) -> int:
        records, _errors = self._load_records()
        return len(records)

    def tail(self, n: int = 1) -> list[dict[str, Any]]:
        return self.read(limit=max(1, int(n)), newest_first=True)

    def stats(self) -> dict[str, Any]:
        records, errors = self._load_records()
        by_type: dict[str, int] = {}
        for record in records:
            event = str(record.get("event_type") or "unknown")
            by_type[event] = by_type.get(event, 0) + 1
        return {"events": len(records), "read_errors": errors, "by_event_type": by_type,
                "last_seq": records[-1].get("seq") if records else 0}

    # -- verification -------------------------------------------------------

    def _load_anchors(self) -> tuple[list[dict[str, Any]], list[str]]:
        anchors: list[dict[str, Any]] = []
        errors: list[str] = []
        if not self.anchor_path.exists():
            return anchors, errors
        try:
            for index, line in enumerate(self.anchor_path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    value = json.loads(line)
                except ValueError:
                    errors.append(f"unreadable anchor line {index}")
                    continue
                if isinstance(value, dict):
                    anchors.append(value)
        except OSError as exc:
            errors.append(f"anchor unreadable: {type(exc).__name__}: {exc}")
        return anchors, errors

    def verify(self, *, require_anchor: bool = True) -> dict[str, Any]:
        """Recompute the chain and compare its head with the anchor."""
        records, errors = self._load_records()
        chain_errors: list[str] = []
        prev_hash = ""
        expected_seq = 1
        for record in records:
            seq = record.get("seq")
            if seq != expected_seq:
                chain_errors.append(f"seq mismatch at {expected_seq}: {seq}")
            declared_prev = str(record.get("prev_hash") or "")
            if expected_seq == 1:
                if declared_prev not in {"", "GENESIS"}:
                    chain_errors.append(f"prev_hash mismatch at seq {seq}")
            elif declared_prev != prev_hash:
                chain_errors.append(f"prev_hash mismatch at seq {seq}")
            recomputed = _record_hash(record, declared_prev if expected_seq == 1 and declared_prev == "GENESIS" else prev_hash)
            if str(record.get("hash") or "") != recomputed:
                chain_errors.append(f"hash mismatch at seq {seq}")
            prev_hash = str(record.get("hash") or "")
            expected_seq += 1
        anchors, anchor_errors = self._load_anchors()
        last_hash = str(records[-1].get("hash") or "") if records else ""
        last_seq = int(records[-1].get("seq") or 0) if records else 0
        anchored = bool(anchors)
        anchor_ok = False
        if anchored:
            latest = anchors[-1]
            anchor_ok = (str(latest.get("hash") or "") == last_hash
                         and int(latest.get("seq") or 0) == last_seq)
            if not anchor_ok:
                errors = errors + ["audit head does not match anchor"]
        elif require_anchor and records:
            errors = errors + ["audit anchor missing"]
        errors = errors + chain_errors + anchor_errors
        return {
            "ok": bool(not errors and (anchor_ok or not require_anchor or not records)),
            "chain_ok": bool(not chain_errors and not [e for e in errors if "unreadable audit" in e]),
            "errors": errors,
            "events": len(records),
            "last_seq": last_seq,
            "last_hash": last_hash,
            "anchored": anchored,
            "anchor_ok": anchor_ok,
            "anchor_path": str(self.anchor_path),
            "anchor_outside_workspace": not str(self.anchor_path).startswith(str(self.workspace) + os.sep),
        }

    def record_anchor(self) -> dict[str, Any]:
        """Write an explicit anchor for the current tail (no-op when empty)."""
        with _file_lock(self.lock_path):
            records, _errors = self._load_records()
            if not records:
                return {"ok": False, "reason": "audit empty"}
            self._append_anchor_locked(records[-1])
        return {"ok": True, "seq": records[-1].get("seq"), "hash": records[-1].get("hash")}


def verify_audit(workspace: str | Path, *, require_anchor: bool = True) -> dict[str, Any]:
    return AuditLog(workspace).verify(require_anchor=require_anchor)


def append_event(workspace: str | Path, event_type: str, **kwargs: Any) -> dict[str, Any]:
    return AuditLog(workspace).append(event_type, **kwargs)


__all__ = [
    "ANCHOR_DIR_ENV",
    "ANCHOR_RELATIVE",
    "AUDIT_RELATIVE",
    "AuditLog",
    "SCHEMA_VERSION",
    "anchor_path",
    "append_event",
    "audit_path",
    "verify_audit",
]
