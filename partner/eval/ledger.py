"""Append-only evidence ledger for self-evolution attempts (task graph step 5).

Every evaluation produces one JSONL record.  The ledger is the audit trail the
self-evolution loop reads when it decides whether a candidate change may be
promoted: what was checked, with which command, what came back, and which
decision followed.

Storage: ``<workspace>/state/evolution/evidence.jsonl`` (append-only, LF JSON
per line).  Readers tolerate a partially written trailing line by ignoring it,
so a crashed writer can never make the ledger unreadable.
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Union
from uuid import uuid4

LEDGER_VERSION = 1
DEFAULT_LEDGER_PATH = "state/evolution/evidence.jsonl"
DEFAULT_DECISIONS_DIR = "state/evolution/decisions"
MAX_TEXT_LENGTH = 4000

EVIDENCE_KINDS = (
    "eval_check",
    "promotion_decision",
    "candidate",
    "note",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clip(text: Any, limit: int = MAX_TEXT_LENGTH) -> str:
    value = str(text or "")
    if len(value) <= limit:
        return value
    return value[:limit] + f"\n...[truncated {len(value) - limit} chars]"


def _new_evidence_id() -> str:
    return f"ev_{uuid4().hex[:12]}"


@dataclass
class EvidenceRecord:
    """One immutable line in the evidence ledger."""

    evidence_id: str = ""
    kind: str = "note"
    candidate_id: str = ""
    task_id: str = ""
    root_job_id: str = ""
    summary: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    version: int = LEDGER_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EvidenceRecord":
        known = {key: data.get(key) for key in cls.__dataclass_fields__ if key in data}
        return cls(**known)


class EvidenceLedger:
    """Durable append-only evidence log for one workspace."""

    def __init__(
        self,
        workspace: Union[str, Path],
        *,
        path: Union[str, Path, None] = None,
    ) -> None:
        self.workspace = Path(workspace)
        self.path = Path(path) if path is not None else self.workspace / DEFAULT_LEDGER_PATH
        self._lock = threading.Lock()

    # -- writing ---------------------------------------------------------
    def append(
        self,
        kind: str,
        *,
        summary: str = "",
        candidate_id: str = "",
        task_id: str = "",
        root_job_id: str = "",
        payload: Optional[Dict[str, Any]] = None,
        evidence_id: str = "",
    ) -> EvidenceRecord:
        if kind not in EVIDENCE_KINDS:
            raise ValueError(f"unknown evidence kind: {kind!r}")
        record = EvidenceRecord(
            evidence_id=str(evidence_id or "").strip() or _new_evidence_id(),
            kind=str(kind),
            candidate_id=str(candidate_id or ""),
            task_id=str(task_id or ""),
            root_job_id=str(root_job_id or ""),
            summary=_clip(summary, 500),
            payload=dict(payload or {}),
            created_at=_now_iso(),
        )
        line = json.dumps(record.to_dict(), ensure_ascii=False, sort_keys=True)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
        return record

    def record(self, kind: str, **kwargs: Any) -> EvidenceRecord:
        """Alias kept for readability at call sites."""
        return self.append(kind, **kwargs)

    # -- reading ---------------------------------------------------------
    def read_all(self) -> List[EvidenceRecord]:
        if not self.path.is_file():
            return []
        records: List[EvidenceRecord] = []
        for raw in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                # A crashed writer may leave a half line; skip it rather than
                # losing the whole audit trail.
                continue
            if not isinstance(data, dict):
                continue
            try:
                records.append(EvidenceRecord.from_dict(data))
            except TypeError:
                continue
        return records

    def records(
        self,
        *,
        kind: str = "",
        candidate_id: str = "",
        limit: Optional[int] = None,
    ) -> List[EvidenceRecord]:
        items = self.read_all()
        if kind:
            items = [item for item in items if item.kind == kind]
        if candidate_id:
            items = [item for item in items if item.candidate_id == candidate_id]
        if limit is not None and limit >= 0:
            items = items[-int(limit):]
        return items

    def latest(self, candidate_id: str, *, kind: str = "") -> Optional[EvidenceRecord]:
        items = self.records(kind=kind, candidate_id=candidate_id, limit=1)
        return items[0] if items else None

    def decisions(self, *, limit: Optional[int] = None) -> List[EvidenceRecord]:
        return self.records(kind="promotion_decision", limit=limit)

    def summary(self) -> Dict[str, Any]:
        items = self.read_all()
        by_kind: Dict[str, int] = {}
        for item in items:
            by_kind[item.kind] = by_kind.get(item.kind, 0) + 1
        return {
            "path": str(self.path),
            "records": len(items),
            "by_kind": by_kind,
            "candidates": len({item.candidate_id for item in items if item.candidate_id}),
        }


def make_record(
    kind: str,
    *,
    summary: str = "",
    candidate_id: str = "",
    payload: Optional[Dict[str, Any]] = None,
) -> EvidenceRecord:
    """Build an unserialised record (useful for tests and dry runs)."""
    return EvidenceRecord(
        evidence_id=_new_evidence_id(),
        kind=kind,
        candidate_id=str(candidate_id or ""),
        summary=_clip(summary, 500),
        payload=dict(payload or {}),
        created_at=_now_iso(),
    )


__all__ = [
    "DEFAULT_DECISIONS_DIR",
    "DEFAULT_LEDGER_PATH",
    "EVIDENCE_KINDS",
    "EvidenceLedger",
    "EvidenceRecord",
    "LEDGER_VERSION",
    "make_record",
]
