"""Unified data model for the Partner data base.

The data base is a **projection/index** over the existing authoritative stores
(``sessions/``, ``conversations/``, ``state/runtime/*/jobs.db``, event logs,
``state/evidence_gate``, ``state/commitments``, eval run results).  It never
replaces them: every record carries a provenance reference back to the source
and the projection can be rebuilt at any time.

Nine entity types are covered by schema version 1:

``session``, ``message``, ``job``, ``tool_call``, ``subagent``, ``approval``,
``claim``, ``verdict``, ``eval_result``.

The module is intentionally dependency-free (stdlib only).
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

DATA_PLATFORM_SCHEMA_VERSION = 2
EXPORT_FORMAT = "partner.data_platform.export/v1"
BACKUP_FORMAT = "partner.data_platform.backup/v1"

ENTITY_TYPES = (
    "session",
    "message",
    "job",
    "tool_call",
    "subagent",
    "approval",
    "claim",
    "verdict",
    "eval_result",
)

#: Required keys inside the canonical payload for each entity type.  Quality
#: checks use this to detect schema drift in the projection.
ENTITY_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "session": ("session_id",),
    "message": ("message_id", "role"),
    "job": ("job_id",),
    "tool_call": ("call_id", "tool"),
    "subagent": ("subagent_id", "status"),
    "approval": ("approval_id", "tool", "status"),
    "claim": ("claim_id", "text"),
    "verdict": ("verdict_id", "verdict"),
    "eval_result": ("run_id", "suite_id"),
}

#: Relation vocabulary for lineage edges.
RELATIONS = (
    "belongs_to",      # child -> owning parent (message -> session, ...)
    "triggered_by",    # job -> triggering message
    "approves",        # approval -> tool_call
    "based_on",        # verdict -> eval_result / claim -> evidence
    "produced",        # job/session -> produced artifact entity
    "derived_from",    # generic derivation
)

#: Default retention policy (days per entity type; ``None`` = keep forever).
DEFAULT_RETENTION_DAYS: dict[str, int | None] = {
    "session": None,
    "message": 365,
    "job": None,
    "tool_call": 90,
    "subagent": 180,
    "approval": 365,
    "claim": None,
    "verdict": None,
    "eval_result": 365,
}


def now_ts() -> float:
    return time.time()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_text(canonical_json(value))


def record_id_for(entity_type: str, canonical_id: str) -> str:
    """Stable, readable record id: ``<entity_type>:<canonical_id>``."""
    return f"{entity_type}:{canonical_id}"


def to_epoch(value: Any) -> float | None:
    """Best-effort conversion of epoch seconds/ms or ISO-8601 to epoch seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 1e12:  # milliseconds since epoch
            number /= 1000.0
        return number if number > 0 else None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
        return number / 1000.0 if number > 1e12 else number
    except ValueError:
        pass
    try:
        normalized = text.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return None


def iso_from_epoch(value: float | None) -> str:
    if value is None:
        return ""
    return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat(timespec="seconds")


@dataclass
class RecordDraft:
    """One canonical record ready to be written into the projection."""

    entity_type: str
    canonical_id: str
    payload: dict[str, Any]
    title: str = ""
    content_text: str = ""
    status: str = ""
    source_system: str = ""
    source_ref: str = ""
    source_version: str = ""
    created_at: float | None = None
    updated_at: float | None = None
    provenance: list[dict[str, Any]] = field(default_factory=list)
    redacted: bool = False
    version: int = 0

    def validate(self) -> list[str]:
        problems: list[str] = []
        if self.entity_type not in ENTITY_TYPES:
            problems.append(f"unknown entity_type {self.entity_type!r}")
        if not str(self.canonical_id or "").strip():
            problems.append("canonical_id is required")
        if not isinstance(self.payload, Mapping):
            problems.append("payload must be an object")
        else:
            for key in ENTITY_REQUIRED_FIELDS.get(self.entity_type, ()):
                if self.payload.get(key) in (None, ""):
                    problems.append(f"payload missing required field {key!r}")
        if not self.source_system:
            problems.append("source_system is required for provenance")
        return problems


@dataclass
class ImportReport:
    imported_at: float
    source: str
    records_created: int = 0
    records_updated: int = 0
    records_unchanged: int = 0
    edges_added: int = 0
    artifacts_added: int = 0
    skipped: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    by_entity: dict[str, int] = field(default_factory=dict)
    redacted_fields: int = 0
    batch_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "imported_at": iso_from_epoch(self.imported_at),
            "source": self.source,
            "records_created": self.records_created,
            "records_updated": self.records_updated,
            "records_unchanged": self.records_unchanged,
            "edges_added": self.edges_added,
            "artifacts_added": self.artifacts_added,
            "by_entity": dict(self.by_entity),
            "redacted_fields": self.redacted_fields,
            "skipped": list(self.skipped)[:100],
            "warnings": list(self.warnings)[:100],
            "batch_id": self.batch_id,
        }


def export_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Render one record row into the stable export shape."""

    return {
        "record_id": record["record_id"],
        "entity_type": record["entity_type"],
        "canonical_id": record["canonical_id"],
        "source_system": record["source_system"],
        "source_ref": record.get("source_ref") or "",
        "source_version": record.get("source_version") or "",
        "title": record.get("title") or "",
        "content_text": record.get("content_text") or "",
        "status": record.get("status") or "",
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
        "version": record.get("version") or 1,
        "sha256": record.get("sha256") or "",
        "redacted": bool(record.get("redacted")),
        "payload": json.loads(record.get("payload_json") or "{}"),
    }
