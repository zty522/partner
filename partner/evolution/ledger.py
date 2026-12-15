"""Append-only hash-chained ledger writer for Sprint18 decision loop.

Every event the loop writes goes through this module so that:
  * the schema (event_type, payload) is fixed;
  * the prev_hash chain is computed consistently;
  * readers can locate the events path without touching governance code.

Public API:
    append_event(workspace, *, event_type, subject_id, project_id, actor,
                 payload=None, evidence_refs=()) -> dict  (the full record)
    read_events(workspace, *, since_seq=0, event_type_prefix=None) -> list
    find_latest_subject(workspace, subject_id) -> dict | None
    count_subjects(workspace) -> dict  # {subject_id: event_count}
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LEDGER_RELATIVE = "share/mind/governance/evolution_events.jsonl"
DECISION_LEDGER_RELATIVE = "share/mind/governance/decision_loop_events.jsonl"
SCHEMA_VERSION = 2


def ledger_path(workspace_root: Path | str) -> Path:
    root = Path(workspace_root)
    epoch = root / "share/mind/governance/evolution_ledger_epoch.json"
    # Once the governance epoch is split, this retired schema-v2 loop gets a
    # separate evidence log and can no longer corrupt the promotion ledger.
    return root / (DECISION_LEDGER_RELATIVE if epoch.is_file() else LEDGER_RELATIVE)


def _read_last_hash(p: Path) -> str:
    if not p.exists():
        return ""
    last = ""
    try:
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    last = line
        if last:
            return json.loads(last).get("event_hash", "")
    except Exception:
        return ""
    return ""


def _read_seq(p: Path) -> int:
    if not p.exists():
        return 0
    seq = 0
    try:
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                    s = r.get("seq", 0)
                    if isinstance(s, int) and s > seq:
                        seq = s
                except Exception:
                    pass
    except Exception:
        return 0
    return seq


def append_event(
    workspace_root: Path | str,
    *,
    event_type: str,
    subject_id: str,
    project_id: str,
    actor: str,
    payload: dict[str, Any] | None = None,
    evidence_refs: tuple[str, ...] = (),
    parents: tuple[str, ...] = (),
) -> dict[str, Any]:
    p = ledger_path(workspace_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    prev_hash = _read_last_hash(p)
    seq = _read_seq(p) + 1
    record = {
        "schema_version": SCHEMA_VERSION,
        "seq": seq,
        "event_type": event_type,
        "occurred_at": datetime.now(timezone.utc).astimezone().isoformat(),
        "actor": actor,
        "subject_id": subject_id,
        "project_id": project_id,
        "parents": list(parents),
        "payload": payload or {},
        "evidence_refs": list(evidence_refs),
        "prev_hash": prev_hash,
    }
    body = json.dumps(record, ensure_ascii=False, sort_keys=True)
    record["event_hash"] = hashlib.sha256((prev_hash + body).encode("utf-8")).hexdigest()
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    anchored, anchor_error = _write_anchor(workspace_root, record)
    if not anchored:
        record["anchor_error"] = anchor_error
    return record


def read_events(
    workspace_root: Path | str,
    *,
    since_seq: int = 0,
    event_type_prefix: str | None = None,
    subject_id: str | None = None,
) -> list[dict[str, Any]]:
    p = ledger_path(workspace_root)
    if not p.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if r.get("seq", 0) < since_seq:
                    continue
                if event_type_prefix and not r.get("event_type", "").startswith(event_type_prefix):
                    continue
                if subject_id and r.get("subject_id") != subject_id:
                    continue
                out.append(r)
    except Exception:
        return []
    return out


def find_latest_subject(workspace_root: Path | str, subject_id: str) -> dict[str, Any] | None:
    last: dict[str, Any] | None = None
    for r in read_events(workspace_root, subject_id=subject_id):
        last = r
    return last


def count_subjects(workspace_root: Path | str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in read_events(workspace_root):
        sid = r.get("subject_id", "")
        if sid:
            out[sid] = out.get(sid, 0) + 1
    return out


def events_for_slot(workspace_root: Path | str, subject_id: str) -> list[dict[str, Any]]:
    """Return the per-event chronological view of one slot's run."""
    return read_events(workspace_root, subject_id=subject_id)


__all__ = [
    "append_event",
    "read_events",
    "find_latest_subject",
    "count_subjects",
    "events_for_slot",
    "ledger_path",
    "SCHEMA_VERSION",
]


# ---------------------------------------------------------------------------
# External anchor + chain verification
# ---------------------------------------------------------------------------
ANCHOR_DIR_ENV = "PARTNER_EVOLUTION_ANCHOR_DIR"
DEFAULT_ANCHOR_DIR = Path("/var/tmp/partner_evolution_anchors")
_ANCHOR_FAILURES_REL = Path("state") / "evolution" / "ledger_anchor_failures.jsonl"


def anchor_path(workspace_root: Path | str) -> Path:
    root = Path(workspace_root).expanduser().resolve()
    base = Path(os.environ.get(ANCHOR_DIR_ENV) or DEFAULT_ANCHOR_DIR)
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
    return base / f"ledger-{digest}.jsonl"


def anchor_record(workspace_root: Path | str, record: dict[str, Any]) -> tuple[bool, str]:
    """Write the external anchor for one ledger record (writer-agnostic hook)."""

    return _write_anchor(workspace_root, record)


def _write_anchor(workspace_root: Path | str, record: dict[str, Any]) -> tuple[bool, str]:
    path = anchor_path(workspace_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        seq = int(record.get("seq") or 0)
        if seq <= 0:
            # Legacy/custom writers may omit seq; anchor the ledger position.
            seq = _read_seq(ledger_path(workspace_root))
        anchor = {
            "schema_version": 1,
            "seq": seq,
            "event_hash": str(record.get("event_hash") or ""),
            "ledger": str(ledger_path(workspace_root)),
            "anchored_at": datetime.now(timezone.utc).astimezone().isoformat(),
        }
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(anchor, ensure_ascii=False) + "\n")
        return True, ""
    except Exception as exc:  # noqa: BLE001 - anchor failure is surfaced below
        failure = {
            "at": datetime.now(timezone.utc).astimezone().isoformat(),
            "anchor_path": str(path),
            "event_hash": str(record.get("event_hash") or ""),
            "error": f"{type(exc).__name__}: {exc}",
        }
        failure_path = Path(workspace_root) / _ANCHOR_FAILURES_REL
        try:
            failure_path.parent.mkdir(parents=True, exist_ok=True)
            with failure_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(failure, ensure_ascii=False) + "\n")
        except Exception:
            pass
        import logging
        logging.getLogger(__name__).warning("ledger external anchor failed: %s", failure["error"])
        return False, failure["error"]


def _record_hash(record: dict[str, Any], prev: str) -> str:
    body = {key: value for key, value in record.items() if key != "event_hash"}
    # Governance schema-v1 events hash the compact canonical body (no prev
    # prefix).  The older unkeyed writer and this module's schema-v2 records
    # hash ``prev + default json``.
    if record.get("event_id") or record.get("idempotency_key"):
        body_bytes = json.dumps(body, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(body_bytes).hexdigest()
    return hashlib.sha256(
        (prev + json.dumps(body, ensure_ascii=False, sort_keys=True)).encode("utf-8")
    ).hexdigest()


def _verify_records(records: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    prev = ""
    expected_seq = 1
    for record in records:
        seq = record.get("seq")
        if seq != expected_seq:
            errors.append(f"seq mismatch at {expected_seq}: {seq}")
        declared_prev = str(record.get("prev_hash") or "")
        if expected_seq == 1:
            # schema-v2 starts from "", governance schema-v1 from "GENESIS".
            if declared_prev not in {"", "GENESIS"}:
                errors.append(f"prev_hash mismatch at seq {seq}")
        elif declared_prev != prev:
            errors.append(f"prev_hash mismatch at seq {seq}")
        recomputed = _record_hash(record, declared_prev if expected_seq == 1 and declared_prev == "GENESIS" else prev)
        if str(record.get("event_hash") or "") != recomputed:
            errors.append(f"event_hash mismatch at seq {seq}")
        prev = str(record.get("event_hash") or "")
        expected_seq += 1
    return errors


def anchor_last_event(workspace_root: Path | str) -> dict[str, Any]:
    """Idempotently anchor the current ledger tail after a writer repair."""

    path = ledger_path(workspace_root)
    if not path.is_file():
        return {"ok": False, "reason": "ledger missing", "anchored": False}
    last = ""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip():
            last = line
    if not last:
        return {"ok": False, "reason": "ledger empty", "anchored": False}
    try:
        record = json.loads(last)
    except ValueError as exc:
        return {"ok": False, "reason": f"unreadable tail: {exc}", "anchored": False}
    chain = verify_chain(workspace_root, require_anchor=False)
    chain_errors = [error for error in (chain.get("errors") or [])
                    if error not in {"ledger head does not match external anchor",
                                     "external anchor missing"}]
    if chain_errors:
        return {"ok": False, "reason": "ledger chain invalid",
                "errors": chain_errors, "anchored": False}
    ok, error = _write_anchor(workspace_root, record)
    return {"ok": ok, "anchored": ok, "error": error,
            "seq": int(record.get("seq") or chain.get("events") or 0),
            "event_hash": str(record.get("event_hash") or "")}


def verify_chain(workspace_root: Path | str, *, require_anchor: bool = True) -> dict[str, Any]:
    """Verify the hash chain and its external anchor.

    Recomputing the whole chain locally is not enough: the latest event hash
    must also match the newest external anchor written outside the workspace.
    """

    path = ledger_path(workspace_root)
    records: list[dict[str, Any]] = []
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError:
                errors = ["unreadable ledger line"]
                return {"ok": False, "errors": errors, "events": len(records),
                        "last_hash": records[-1].get("event_hash") if records else "",
                        "anchor_ok": False, "anchored": False}
            if isinstance(value, dict):
                records.append(value)
    errors = _verify_records(records)
    last_hash = str(records[-1].get("event_hash") or "") if records else ""
    anchor = anchor_path(workspace_root)
    anchors: list[dict[str, Any]] = []
    if anchor.is_file():
        for line in anchor.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                anchors.append(value)
    anchored = bool(anchors)
    anchor_ok = False
    if anchored:
        latest = anchors[-1]
        anchor_ok = (str(latest.get("event_hash") or "") == last_hash
                     and int(latest.get("seq") or 0) == len(records))
        if not anchor_ok:
            errors.append("ledger head does not match external anchor")
    elif require_anchor:
        errors.append("external anchor missing")
    return {"ok": bool(not errors and (anchor_ok or not require_anchor)),
            "errors": errors, "events": len(records), "last_hash": last_hash,
            "anchor_ok": anchor_ok, "anchored": anchored,
            "anchor_path": str(anchor)}


__all__ += ["ANCHOR_DIR_ENV", "anchor_path", "anchor_record", "anchor_last_event", "verify_chain"]
