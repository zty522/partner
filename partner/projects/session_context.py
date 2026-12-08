"""Conversation-id → project-id mapping with TTL.

Backed by an append-only JSONL file under
``<workspace>/state/application/session_context.jsonl``.  Each row is one
``(conversation_id, project_id, last_seen_iso)`` triple; lookup walks the
file once and returns the most recent non-expired project_id.

Used by :mod:`partner.application.project_classifier` as the L2 source
when a user sends a follow-up in the same conversation without restating
the project.  ADR 0099 §3.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class SessionBinding:
    conversation_id: str
    project_id: str
    last_seen: float
    created_at: float


@dataclass
class SessionContext:
    """Maps conversation_id -> project_id with a TTL (default 24h).

    The store is intentionally a flat append-only file so that a future
    multi-instance deployment can share state via the same on-disk
    convention without taking a lock.
    """

    workspace_root: Path
    ttl_seconds: int = 86400  # 24h
    _path: Path = field(init=False, repr=False)

    def __post_init__(self) -> None:
        root = Path(self.workspace_root).expanduser().resolve()
        # workspace may be root or .../instances/<id>; collapse to root
        if root.parent.name == "instances":
            root = root.parent.parent
        self._path = root / "state" / "application" / "session_context.jsonl"
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # touch so reads on an empty workspace still work
        if not self._path.exists():
            self._path.touch()

    # ------------------------------------------------------------------ write

    def bind(self, conversation_id: str, project_id: str) -> SessionBinding:
        """Record (or refresh) the conversation → project binding.

        Appends a new row; the most-recent row wins on lookup.  Older rows
        are NOT rewritten — they age out via TTL.
        """
        now = time.time()
        binding = SessionBinding(
            conversation_id=str(conversation_id),
            project_id=str(project_id),
            last_seen=now,
            created_at=now,
        )
        # Append-only: cheaper than rewriting, history preserved
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "conversation_id": binding.conversation_id,
                "project_id": binding.project_id,
                "last_seen": binding.last_seen,
                "created_at": binding.created_at,
            }, ensure_ascii=False) + "\n")
        return binding

    # ------------------------------------------------------------------- read

    def lookup(self, conversation_id: str, *, now: Optional[float] = None) -> Optional[str]:
        """Return the freshest non-expired project_id for ``conversation_id``.

        Returns None if the conversation has no live binding.
        """
        cid = str(conversation_id)
        if not cid:
            return None
        now = float(now) if now is not None else time.time()
        freshest_ts = -1.0
        freshest_pid: Optional[str] = None
        if not self._path.exists():
            return None
        try:
            with self._path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(row, dict):
                        continue
                    if row.get("conversation_id") != cid:
                        continue
                    last_seen = float(row.get("last_seen") or 0.0)
                    if now - last_seen > self.ttl_seconds:
                        continue
                    if last_seen > freshest_ts:
                        freshest_ts = last_seen
                        freshest_pid = str(row.get("project_id") or "") or None
        except OSError:
            return None
        return freshest_pid

    # ----------------------------------------------------------------- evict

    def evict_expired(self, *, now: Optional[float] = None) -> int:
        """Rewrite the file with only fresh rows.  Returns the evicted count.

        This is the only operation that rewrites the file; it is best
        called opportunistically (e.g. once an hour from a cron) so the
        lookup hot path stays cheap.
        """
        now = float(now) if now is not None else time.time()
        if not self._path.exists():
            return 0
        kept: list[dict] = []
        evicted = 0
        try:
            with self._path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        # corrupt line: count as evicted, drop it
                        evicted += 1
                        continue
                    last_seen = float(row.get("last_seen") or 0.0)
                    if now - last_seen > self.ttl_seconds:
                        evicted += 1
                        continue
                    kept.append(row)
        except OSError:
            return 0
        # Atomic rewrite: temp + replace
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        try:
            with tmp.open("w", encoding="utf-8") as fh:
                for row in kept:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            os.replace(tmp, self._path)
        except OSError:
            # Don't leak the temp
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            return 0
        return evicted


__all__ = ["SessionBinding", "SessionContext"]
