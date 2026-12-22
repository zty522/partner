"""Human gate, promotion gate and rollback for the RSI prototype.

Lifecycle (all durable under ``<workspace>/state/evolution/rsi/``):

    JSON spec -> candidate -> deterministic verification evidence
              -> explicit human approval (or rejection) bound to
                 candidate_hash + evidence_hash
              -> promotion decision promote | reject | inconclusive
                 (append-only ``decisions.jsonl`` + existing evolution ledger)

Promotion is impossible without a verified evidence bundle and a human
approval whose hashes match the current candidate/evidence.  Candidates that
touch protected (but non-immutable) paths additionally need a human
protected-file review record.  Promotion writes backups and a rollback pointer
before changing the live tree; ``rollback_promotion`` restores them.

The existing evolution ledger is reused read-only: its hash chain and external
anchor apply to the events appended here, and promotion verifies that chain
before applying a change.  No event/flow definitions and no user navigation are
added.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from partner.evolution import ledger
from partner.evolution.rsi_candidate import (
    CandidateIntegrityError, RsiCandidate, apply_change_text, assert_candidate_integrity,
    build_candidate, candidate_dir, candidate_path, candidate_to_dict, immutable_violations,
    load_candidate, protected_review_paths, rsi_state_root, save_candidate, sha256_file,
)
from partner.evolution.rsi_verify import (
    EvidenceIntegrityError, evidence_path, load_evidence, verify_candidate,
)

APPROVAL_SCHEMA_VERSION = 1
DECISION_SCHEMA_VERSION = 1
ROLLBACK_SCHEMA_VERSION = 1
VALID_APPROVAL_DECISIONS = ("approve", "reject")
VALID_PROMOTION_DECISIONS = ("promote", "reject", "inconclusive")
PROPOSE_SPEC_FIELDS = (
    "candidate_id", "kind", "changes", "hypothesis", "evidence_refs", "author",
    "risk", "base_revision", "created_at",
)


class GateIntegrityError(ValueError):
    """A durable gate record no longer matches its stored hash."""


# ---------------------------------------------------------------------------
# Small durable-record helpers
# ---------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat()


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _seal(body: Mapping[str, Any], field: str) -> dict[str, Any]:
    sealed = dict(body)
    sealed[field] = _sha256_text(_canonical(body))
    return sealed


def _verify_sealed(record: Mapping[str, Any], field: str) -> None:
    declared = str(record.get(field) or "")
    body = {key: value for key, value in record.items() if key != field}
    expected = _sha256_text(_canonical(body))
    if not declared or declared != expected:
        raise GateIntegrityError(
            f"{field} mismatch (declared {declared[:12]}, computed {expected[:12]})")


def _append_jsonl(path: Path, row: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def _read_records(path: Path, hash_field: str) -> list[dict[str, Any]]:
    """Read an append-only record file, failing closed on malformed/tampered lines."""

    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise GateIntegrityError(f"{path.name}: unreadable record line") from exc
        if not isinstance(row, dict):
            raise GateIntegrityError(f"{path.name}: record is not an object")
        _verify_sealed(row, hash_field)
        records.append(row)
    return records


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def _ledger_event(workspace: Path, event_type: str, candidate_id: str, *, actor: str,
                  payload: Mapping[str, Any], evidence_refs: Iterable[str] = ()) -> dict[str, Any]:
    return ledger.append_event(
        workspace, event_type=event_type, subject_id=f"rsi:{candidate_id}",
        project_id="partner", actor=str(actor or "system"), payload=dict(payload),
        evidence_refs=tuple(str(ref) for ref in evidence_refs if str(ref or "").strip()),
    )


def _event_ref(event: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not event:
        return None
    return {"seq": event.get("seq"), "event_hash": event.get("event_hash"),
            "event_type": event.get("event_type")}


def _record_paths(workspace: str | Path, candidate_id: str) -> dict[str, Path]:
    base = candidate_dir(workspace, candidate_id)
    return {
        "dir": base,
        "approvals": base / "approvals.jsonl",
        "protected_reviews": base / "protected_reviews.jsonl",
        "decision": base / "decision.json",
        "rollback": base / "rollback.json",
    }


def decisions_path(workspace: str | Path) -> Path:
    return rsi_state_root(workspace) / "decisions.jsonl"


def rollbacks_path(workspace: str | Path) -> Path:
    return rsi_state_root(workspace) / "rollbacks.jsonl"


# ---------------------------------------------------------------------------
# Human approval and protected-file review
# ---------------------------------------------------------------------------
def _is_sha256(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text)


def _candidate_and_evidence(ws: Path, candidate: RsiCandidate | str,
                            evidence_hash: str) -> tuple[RsiCandidate, str]:
    if isinstance(candidate, RsiCandidate):
        assert_candidate_integrity(candidate)
        resolved = candidate
    else:
        resolved = load_candidate(candidate, ws)
    path = evidence_path(ws, resolved.candidate_id, resolved.content_hash)
    if not path.is_file():
        raise ValueError("verification evidence missing for candidate")
    evidence = load_evidence(path)
    if str(evidence.get("candidate_hash") or "") != resolved.content_hash:
        raise GateIntegrityError("evidence is not bound to the candidate content hash")
    digest = str(evidence.get("evidence_hash") or "")
    if not _is_sha256(evidence_hash) or digest != str(evidence_hash).strip().lower():
        raise ValueError("evidence_hash does not match the stored evidence bundle")
    return resolved, digest


def _record_human_decision(workspace: str | Path, candidate: RsiCandidate | str,
                           evidence_hash: str, *, kind: str, reviewer: str,
                           decision: str, reason: str, decided_at: str = "",
                           write_ledger: bool = True) -> dict[str, Any]:
    ws = Path(workspace).expanduser().resolve()
    resolved, digest = _candidate_and_evidence(ws, candidate, evidence_hash)
    decision_norm = str(decision or "").strip().lower()
    if decision_norm not in VALID_APPROVAL_DECISIONS:
        raise ValueError(f"decision must be one of {VALID_APPROVAL_DECISIONS}")
    reviewer = str(reviewer or "").strip()
    reason = str(reason or "").strip()
    if not reviewer:
        raise ValueError("reviewer is required")
    if not reason:
        raise ValueError("reason is required")
    paths = _record_paths(ws, resolved.candidate_id)
    if kind == "human_approval":
        record_file, hash_field, event_type = paths["approvals"], "approval_hash", "evolution.rsi_approval"
        body = {"schema_version": APPROVAL_SCHEMA_VERSION, "kind": kind,
                "candidate_id": resolved.candidate_id, "candidate_hash": resolved.content_hash,
                "evidence_hash": digest, "reviewer": reviewer, "decision": decision_norm,
                "reason": reason, "decided_at": decided_at or _now()}
        evidence_refs = (str(evidence_path(ws, resolved.candidate_id, resolved.content_hash)),
                         str(record_file))
    elif kind == "protected_review":
        if not resolved.protected_paths:
            raise ValueError("candidate does not touch protected files; no protected review needed")
        record_file = paths["protected_reviews"]
        hash_field, event_type = "protected_review_hash", "evolution.rsi_protected_review"
        body = {"schema_version": APPROVAL_SCHEMA_VERSION, "kind": kind,
                "candidate_id": resolved.candidate_id, "candidate_hash": resolved.content_hash,
                "evidence_hash": digest, "reviewer": reviewer, "decision": decision_norm,
                "reason": reason, "protected_paths": list(resolved.protected_paths),
                "decided_at": decided_at or _now()}
        evidence_refs = (str(evidence_path(ws, resolved.candidate_id, resolved.content_hash)),
                         str(record_file))
    else:
        raise ValueError(f"unknown human decision kind: {kind}")
    record = _seal(body, hash_field)
    event = None
    if write_ledger:
        event = _ledger_event(ws, event_type, resolved.candidate_id, actor=reviewer,
                              payload=record, evidence_refs=evidence_refs)
    _append_jsonl(record_file, record)
    return {"record": record, hash_field: record[hash_field], "path": str(record_file),
            "ledger": _event_ref(event)}


def record_approval(workspace: str | Path, candidate: RsiCandidate | str,
                    evidence_hash: str, *, reviewer: str, decision: str = "approve",
                    reason: str = "", decided_at: str = "",
                    write_ledger: bool = True) -> dict[str, Any]:
    """Record an explicit human approve/reject bound to candidate + evidence hashes."""

    result = _record_human_decision(workspace, candidate, evidence_hash, kind="human_approval",
                                    reviewer=reviewer, decision=decision, reason=reason,
                                    decided_at=decided_at, write_ledger=write_ledger)
    result["approval"] = result["record"]
    result["approval_hash"] = result["approval_hash"]
    return result


def record_protected_review(workspace: str | Path, candidate: RsiCandidate | str,
                            evidence_hash: str, *, reviewer: str, reason: str = "",
                            decided_at: str = "",
                            write_ledger: bool = True) -> dict[str, Any]:
    """Record the human protected-file review required for non-core protected files."""

    result = _record_human_decision(workspace, candidate, evidence_hash, kind="protected_review",
                                    reviewer=reviewer, decision="approve", reason=reason,
                                    decided_at=decided_at, write_ledger=write_ledger)
    result["review"] = result["record"]
    return result


def latest_approval(workspace: str | Path, candidate_id: str) -> dict[str, Any] | None:
    rows = _read_records(_record_paths(workspace, candidate_id)["approvals"], "approval_hash")
    return rows[-1] if rows else None


def latest_protected_review(workspace: str | Path, candidate_id: str) -> dict[str, Any] | None:
    rows = _read_records(_record_paths(workspace, candidate_id)["protected_reviews"],
                         "protected_review_hash")
    return rows[-1] if rows else None


# ---------------------------------------------------------------------------
# Promotion gate
# ---------------------------------------------------------------------------
def _record_orphan_decision(ws: Path, candidate_id: str, *, decision: str, reason: str,
                            actor: str) -> dict[str, Any]:
    """Record a decision when the candidate record itself is missing/unreadable."""

    body = {"schema_version": DECISION_SCHEMA_VERSION, "kind": "promotion_decision",
            "candidate_id": str(candidate_id), "candidate_hash": "", "decision": decision,
            "reason": reason, "actor": actor, "decided_at": _now(), "lineage": {}}
    record = _seal(body, "decision_hash")
    event = _ledger_event(ws, "evolution.rsi_promotion", str(candidate_id), actor=actor,
                          payload=record, evidence_refs=())
    try:
        cdir = candidate_dir(ws, str(candidate_id))
        _write_json(cdir / "decision.json", record)
    except ValueError:
        pass
    _append_jsonl(decisions_path(ws), record)
    return {"decision": decision, "promoted": False, "reason": reason,
            "decision_hash": record["decision_hash"], "decision_record": record,
            "promotion": None, "ledger": _event_ref(event), "applied": [],
            "rollback": None, "lineage": {}}


def _write_decision(ws: Path, candidate: RsiCandidate, *, decision: str, reason: str,
                    actor: str, lineage: Mapping[str, Any],
                    extra: Mapping[str, Any] | None = None,
                    evidence_refs: Iterable[str] = (),
                    write_ledger: bool = True) -> dict[str, Any]:
    body = {"schema_version": DECISION_SCHEMA_VERSION, "kind": "promotion_decision",
            "candidate_id": candidate.candidate_id, "candidate_hash": candidate.content_hash,
            "decision": decision, "reason": str(reason or ""), "actor": str(actor or "system"),
            "decided_at": _now(), "lineage": dict(lineage)}
    body.update(dict(extra or {}))
    for key, value in lineage.items():
        body.setdefault(key, value)
    record = _seal(body, "decision_hash")
    event = (_ledger_event(ws, "evolution.rsi_promotion", candidate.candidate_id, actor=actor,
                           payload=record, evidence_refs=evidence_refs)
             if write_ledger else None)
    _append_jsonl(decisions_path(ws), record)
    _write_json(candidate_dir(ws, candidate.candidate_id) / "decision.json", record)
    return {"decision": decision, "promoted": decision == "promote", "reason": reason,
            "decision_hash": record["decision_hash"], "decision_record": record,
            "promotion": record if decision == "promote" else None,
            "ledger": _event_ref(event), "applied": list(record.get("applied") or []),
            "rollback": record.get("rollback"), "lineage": dict(lineage)}


def _promotions(workspace: str | Path) -> tuple[list[dict[str, Any]], set[str]]:
    decisions = _read_records(decisions_path(workspace), "decision_hash")
    rollbacks = _read_records(rollbacks_path(workspace), "rollback_hash")
    rolled_back = {str(row.get("promotion_id") or "") for row in rollbacks}
    promotions = [row for row in decisions if row.get("decision") == "promote"]
    return promotions, rolled_back


def _latest_active_promotion(workspace: str | Path, targets: Iterable[str] | None = None) -> dict[str, Any] | None:
    promotions, rolled_back = _promotions(workspace)
    wanted = set(targets or ())
    for record in reversed(promotions):
        if str(record.get("promotion_id") or "") in rolled_back:
            continue
        if wanted and not wanted.intersection(str(path) for path in record.get("applied") or []):
            continue
        return record
    return None


def _latest_decision(workspace: str | Path, candidate_id: str) -> dict[str, Any] | None:
    rows = _read_records(decisions_path(workspace), "decision_hash")
    for row in reversed(rows):
        if str(row.get("candidate_id") or "") == str(candidate_id):
            return row
    return None


def _target_hashes(root: Path, paths: Iterable[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in paths:
        target = root / path
        out[path] = sha256_file(target) if target.is_file() else ""
    return out


def _restore_originals(repo: Path, originals: Mapping[str, str | None]) -> None:
    for path, original in originals.items():
        target = repo / path
        if original is None:
            if target.exists():
                target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(original, encoding="utf-8")


def promote_candidate(workspace: str | Path, candidate_id: str, *, repo_root: str | Path,
                      actor: str = "promotion-gate") -> dict[str, Any]:
    """Promote only when verified evidence + a bound human approval exist."""

    ws = Path(workspace).expanduser().resolve()
    repo = Path(repo_root).expanduser().resolve()
    if not repo.is_dir():
        raise ValueError(f"repo_root is not a directory: {repo_root}")
    cid = str(candidate_id or "")
    try:
        candidate = load_candidate(cid, ws)
    except CandidateIntegrityError as exc:
        return _record_orphan_decision(ws, cid, decision="reject",
                                       reason=f"candidate integrity check failed: {exc}", actor=actor)
    except FileNotFoundError as exc:
        return _record_orphan_decision(ws, cid, decision="reject",
                                       reason=f"candidate not found: {exc}", actor=actor)

    lineage: dict[str, Any] = {"candidate_hash": candidate.content_hash}
    base_refs = (str(candidate_path(ws, candidate.candidate_id)),)

    violations = immutable_violations(candidate.targets)
    if not candidate.immutable_core_ok or violations:
        return _write_decision(
            ws, candidate, decision="reject", actor=actor, lineage=lineage, evidence_refs=base_refs,
            reason="immutable core rejected: " + ", ".join(violations or candidate.targets))

    ev_path = evidence_path(ws, candidate.candidate_id, candidate.content_hash)
    if not ev_path.is_file():
        return _write_decision(
            ws, candidate, decision="inconclusive", actor=actor, lineage=lineage,
            evidence_refs=base_refs,
            reason="verification evidence missing; run the deterministic verifier first")
    try:
        evidence = load_evidence(ev_path)
    except EvidenceIntegrityError as exc:
        return _write_decision(
            ws, candidate, decision="reject", actor=actor, lineage=lineage,
            evidence_refs=base_refs,
            reason=f"verification evidence integrity check failed: {exc}")
    ev_digest = str(evidence.get("evidence_hash") or "")
    lineage["evidence_hash"] = ev_digest
    if str(evidence.get("candidate_hash") or "") != candidate.content_hash:
        return _write_decision(
            ws, candidate, decision="reject", actor=actor, lineage=lineage,
            evidence_refs=base_refs + (str(ev_path),),
            reason="verification evidence is not bound to the candidate content hash")
    status = str(evidence.get("status") or "")
    if status == "rejected":
        return _write_decision(
            ws, candidate, decision="reject", actor=actor, lineage=lineage,
            evidence_refs=base_refs + (str(ev_path),),
            reason="verifier rejected candidate: " + str(evidence.get("reason") or "unknown reason"))
    if status != "verified" or evidence.get("passed") is not True:
        return _write_decision(
            ws, candidate, decision="inconclusive", actor=actor, lineage=lineage,
            evidence_refs=base_refs + (str(ev_path),),
            reason="verification incomplete: " + (str(evidence.get("reason") or "") or f"status={status}"))

    refs = base_refs + (str(ev_path),)
    try:
        approval = latest_approval(ws, candidate.candidate_id)
    except GateIntegrityError as exc:
        return _write_decision(
            ws, candidate, decision="reject", actor=actor, lineage=lineage, evidence_refs=refs,
            reason=f"approval record integrity check failed: {exc}")
    if approval is None:
        return _write_decision(
            ws, candidate, decision="inconclusive", actor=actor, lineage=lineage,
            evidence_refs=refs,
            reason="human approval missing; promotion requires an explicit human approval record")
    lineage["approval_hash"] = approval.get("approval_hash")
    if approval.get("decision") == "reject":
        return _write_decision(
            ws, candidate, decision="reject", actor=actor, lineage=lineage,
            evidence_refs=refs + (str(_record_paths(ws, candidate.candidate_id)["approvals"]),),
            reason=f"human reviewer {approval.get('reviewer')} rejected: {approval.get('reason')}")
    if approval.get("decision") != "approve":
        return _write_decision(
            ws, candidate, decision="reject", actor=actor, lineage=lineage,
            evidence_refs=refs + (str(_record_paths(ws, candidate.candidate_id)["approvals"]),),
            reason="approval record has an unknown decision")
    if (approval.get("candidate_hash") != candidate.content_hash
            or approval.get("evidence_hash") != ev_digest):
        return _write_decision(
            ws, candidate, decision="reject", actor=actor, lineage=lineage,
            evidence_refs=refs + (str(_record_paths(ws, candidate.candidate_id)["approvals"]),),
            reason="approval is not bound to the current candidate/evidence (hash mismatch)")

    protected = list(candidate.protected_paths)
    if protected:
        try:
            review = latest_protected_review(ws, candidate.candidate_id)
        except GateIntegrityError as exc:
            return _write_decision(
                ws, candidate, decision="reject", actor=actor, lineage=lineage, evidence_refs=refs,
                reason=f"protected-file review integrity check failed: {exc}")
        if review is None:
            return _write_decision(
                ws, candidate, decision="inconclusive", actor=actor, lineage=lineage,
                evidence_refs=refs,
                reason="protected-file review missing for: " + ", ".join(protected))
        lineage["protected_review_hash"] = review.get("protected_review_hash")
        if review.get("decision") != "approve":
            return _write_decision(
                ws, candidate, decision="reject", actor=actor, lineage=lineage,
                evidence_refs=refs + (str(_record_paths(ws, candidate.candidate_id)["protected_reviews"]),),
                reason="protected-file review did not approve the candidate")
        if (review.get("candidate_hash") != candidate.content_hash
                or review.get("evidence_hash") != ev_digest):
            return _write_decision(
                ws, candidate, decision="reject", actor=actor, lineage=lineage,
                evidence_refs=refs + (str(_record_paths(ws, candidate.candidate_id)["protected_reviews"]),),
                reason="protected-file review is not bound to the current candidate/evidence")
        refs = refs + (str(_record_paths(ws, candidate.candidate_id)["protected_reviews"]),)

    try:
        chain = ledger.verify_chain(ws)
    except Exception as exc:  # noqa: BLE001 - fail closed on any chain-check error
        chain = {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"],
                 "events": 0, "anchor_ok": False}
    if not chain.get("ok"):
        chain_errors = [str(error) for error in (chain.get("errors") or ["unknown error"])]
        return _write_decision(
            ws, candidate, decision="reject", actor=actor, lineage=lineage,
            evidence_refs=refs, write_ledger=False,
            extra={"ledger_chain": {
                "ok": False, "errors": chain_errors,
                "events": chain.get("events", 0),
                "anchor_ok": chain.get("anchor_ok", False),
            }},
            reason="ledger chain check failed; refusing to promote: " + "; ".join(chain_errors))

    pre_hashes = _target_hashes(repo, candidate.targets)
    stale = [path for path, digest in candidate.base_hash_map.items()
             if pre_hashes.get(path, "") != digest]
    if stale:
        return _write_decision(
            ws, candidate, decision="reject", actor=actor, lineage=lineage, evidence_refs=refs,
            reason="live target changed since candidate base revision: " + ", ".join(stale))

    promotions, rolled_back = _promotions(ws)
    already = next((row for row in reversed(promotions)
                    if row.get("candidate_hash") == candidate.content_hash
                    and str(row.get("promotion_id") or "") not in rolled_back), None)
    if already is not None:
        return {"decision": "promote", "promoted": True, "reason": "already promoted",
                "already_promoted": True, "decision_record": already,
                "decision_hash": already.get("decision_hash"), "promotion": already,
                "ledger": None, "applied": list(already.get("applied") or []),
                "rollback": already.get("rollback"),
                "lineage": dict(already.get("lineage") or {})}
    parent = _latest_active_promotion(ws, candidate.targets)
    parent_id = str(parent.get("promotion_id") or "") if parent else ""
    promotion_number = len(promotions) + 1
    promotion_id = f"promo-{candidate.content_hash[:12]}-{promotion_number}"
    backup_dir = candidate_dir(ws, candidate.candidate_id) / "promotions" / promotion_id / "backup"

    originals: dict[str, str | None] = {}
    new_texts: dict[str, str] = {}
    for change in candidate.changes:
        target = repo / change.path
        resolved = target.resolve()
        if resolved != repo and repo not in resolved.parents:
            return _write_decision(
                ws, candidate, decision="reject", actor=actor, lineage=lineage, evidence_refs=refs,
                reason=f"candidate target escapes repository: {change.path}")
        current = target.read_text(encoding="utf-8") if target.is_file() else None
        try:
            new_texts[change.path] = apply_change_text(change, current)
        except ValueError as exc:
            return _write_decision(
                ws, candidate, decision="reject", actor=actor, lineage=lineage, evidence_refs=refs,
                reason=f"candidate could not be applied: {exc}")
        originals[change.path] = current

    written: list[str] = []
    try:
        for path, original in originals.items():
            target = repo / path
            if original is not None:
                backup_target = backup_dir / path
                backup_target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup_target)
            target.parent.mkdir(parents=True, exist_ok=True)
            written.append(path)
            target.write_text(new_texts[path], encoding="utf-8")
    except OSError as exc:
        _restore_originals(repo, {path: originals[path] for path in written})
        return _write_decision(
            ws, candidate, decision="reject", actor=actor, lineage=lineage, evidence_refs=refs,
            reason=f"apply failed and was rolled back: {exc}")

    rollback = {
        "type": "file_backup",
        "backup_dir": str(backup_dir),
        "targets": {
            path: {"pre_sha256": _sha256_text(original or ""), "created": original is None}
            for path, original in originals.items()
        },
        "restore": "python -m partner.evolution.rsi_gate rollback "
                   "--workspace <workspace> --candidate <candidate_id> --repo <repo_root>",
    }
    extra = {
        "promotion_id": promotion_id,
        "applied": list(candidate.targets),
        "parent_promotion_id": parent_id,
        "rollback": rollback,
        "pre_hashes": pre_hashes,
        "rule": "deterministic verification passed + human approval"
                + (" + protected-file review" if protected else ""),
    }
    try:
        return _write_decision(
            ws, candidate, decision="promote", actor=actor, lineage=lineage, extra=extra,
            evidence_refs=refs + (str(backup_dir),),
            reason="verification passed, human approval bound to evidence, files promoted")
    except Exception:
        _restore_originals(repo, originals)
        raise


# ---------------------------------------------------------------------------
# Rollback + lookup
# ---------------------------------------------------------------------------
def rollback_lookup(workspace: str | Path, *, candidate_id: str | None = None,
                    target: str | None = None) -> dict[str, Any]:
    """Return the latest matching promotion, its rollback record and status."""

    ws = Path(workspace).expanduser().resolve()
    promotions, _ = _promotions(ws)
    rollbacks = _read_records(rollbacks_path(ws), "rollback_hash")
    wanted_target = str(target or "").strip().replace("\\", "/")
    matches = []
    for record in promotions:
        if candidate_id and str(record.get("candidate_id") or "") != str(candidate_id):
            continue
        if wanted_target and wanted_target not in [str(path) for path in record.get("applied") or []]:
            continue
        matches.append(record)
    if not matches:
        return {"found": False, "promotion": None, "rollback": None, "status": "none",
                "parent_promotion_id": ""}
    record = matches[-1]
    rollback = None
    for row in reversed(rollbacks):
        if str(row.get("promotion_id") or "") == str(record.get("promotion_id") or ""):
            rollback = row
            break
    return {"found": True, "promotion": record, "rollback": rollback,
            "status": "rolled_back" if rollback else "promoted",
            "parent_promotion_id": str(record.get("parent_promotion_id") or "")}


def rollback_promotion(workspace: str | Path, candidate_or_promotion_id: str, *,
                       repo_root: str | Path, actor: str = "rollback") -> dict[str, Any]:
    """Restore the pre-promotion file contents recorded by a promotion."""

    ws = Path(workspace).expanduser().resolve()
    repo = Path(repo_root).expanduser().resolve()
    if not repo.is_dir():
        raise ValueError(f"repo_root is not a directory: {repo_root}")
    promotions, _ = _promotions(ws)
    key = str(candidate_or_promotion_id or "")
    record = next((row for row in reversed(promotions)
                   if str(row.get("promotion_id") or "") == key), None)
    if record is None:
        record = next((row for row in reversed(promotions)
                       if str(row.get("candidate_id") or "") == key), None)
    if record is None:
        raise ValueError(f"no promotion found for {candidate_or_promotion_id!r}")
    promotion_id = str(record.get("promotion_id") or "")
    for row in reversed(_read_records(rollbacks_path(ws), "rollback_hash")):
        if str(row.get("promotion_id") or "") == promotion_id:
            return {"ok": False, "reason": "promotion already rolled back",
                    "promotion_id": promotion_id, "rollback": row}
    rollback = record.get("rollback") or {}
    backup_dir = Path(str(rollback.get("backup_dir") or ""))
    targets = rollback.get("targets") or {}
    if not targets:
        raise ValueError("promotion has no rollback targets")
    restore_plan: list[tuple[str, Path, str]] = []
    delete_paths: list[Path] = []
    for path, info in targets.items():
        target = repo / path
        if info.get("created"):
            delete_paths.append(target)
            continue
        backup = backup_dir / path
        if not backup.is_file():
            raise ValueError(f"rollback backup missing: {path}")
        expected = str(info.get("pre_sha256") or "")
        if expected and sha256_file(backup) != expected:
            raise ValueError(f"rollback backup hash mismatch: {path}")
        restore_plan.append((path, backup, str(info.get("created"))))
    restored: list[str] = []
    deleted: list[str] = []
    for path, backup, _ in restore_plan:
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup, target)
        restored.append(path)
    for target in delete_paths:
        if target.exists():
            target.unlink()
            deleted.append(str(target.relative_to(repo)).replace("\\", "/"))
    body = {"schema_version": ROLLBACK_SCHEMA_VERSION, "kind": "rollback",
            "promotion_id": promotion_id, "candidate_id": record.get("candidate_id", ""),
            "candidate_hash": record.get("candidate_hash", ""), "actor": str(actor),
            "restored": restored, "deleted": deleted, "restored_at": _now()}
    rollback_record = _seal(body, "rollback_hash")
    _append_jsonl(rollbacks_path(ws), rollback_record)
    try:
        _write_json(candidate_dir(ws, str(record.get("candidate_id") or "")) / "rollback.json",
                    rollback_record)
    except ValueError:
        pass
    event = _ledger_event(ws, "evolution.rsi_rollback", str(record.get("candidate_id") or ""),
                          actor=actor, payload=rollback_record,
                          evidence_refs=(str(decisions_path(ws)),))
    return {"ok": True, "promotion_id": promotion_id, "restored": restored, "deleted": deleted,
            "rollback": rollback_record, "rollback_hash": rollback_record["rollback_hash"],
            "ledger": _event_ref(event)}


def candidate_status(workspace: str | Path, candidate_id: str) -> dict[str, Any]:
    """Summarize the durable gate state for one candidate."""

    ws = Path(workspace).expanduser().resolve()
    status: dict[str, Any] = {"candidate_id": str(candidate_id)}
    try:
        candidate = load_candidate(str(candidate_id), ws)
        status["candidate"] = {
            "hash": candidate.content_hash, "targets": list(candidate.targets),
            "immutable_core_ok": candidate.immutable_core_ok,
            "protected_paths": list(candidate.protected_paths),
        }
        ev_path = evidence_path(ws, candidate.candidate_id, candidate.content_hash)
        if ev_path.is_file():
            try:
                evidence = load_evidence(ev_path)
                status["verification"] = {
                    "status": evidence.get("status"), "passed": evidence.get("passed"),
                    "evidence_hash": evidence.get("evidence_hash"),
                    "reason": evidence.get("reason"), "path": str(ev_path),
                }
            except EvidenceIntegrityError as exc:
                status["verification"] = {"error": str(exc), "path": str(ev_path)}
    except (CandidateIntegrityError, FileNotFoundError) as exc:
        status["candidate_error"] = str(exc)
    for key, loader in (("approval", latest_approval), ("protected_review", latest_protected_review)):
        try:
            status[key] = loader(ws, str(candidate_id))
        except (GateIntegrityError, ValueError) as exc:
            status[key] = {"error": str(exc)}
    try:
        status["latest_decision"] = _latest_decision(ws, str(candidate_id))
    except GateIntegrityError as exc:
        status["latest_decision"] = {"error": str(exc)}
    return status


# ---------------------------------------------------------------------------
# Proposal intake (JSON spec -> content-hashed candidate)
# ---------------------------------------------------------------------------
def propose_candidate(workspace: str | Path, repo_root: str | Path, spec: Any, *,
                      base_revision: str = "") -> dict[str, Any]:
    """Validate a JSON spec against a repo and save a content-hashed candidate.

    ``spec`` is a JSON file path or a mapping with the candidate fields.  Base
    hashes are always read from ``repo_root``; ``base_revision`` (or the spec's
    own field) is recorded as metadata.  No shell, network or git command runs.
    """

    if isinstance(spec, (str, Path)):
        path = Path(spec)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"candidate spec unreadable: {exc}") from exc
    else:
        data = spec
    if not isinstance(data, Mapping):
        raise ValueError("candidate spec must be a JSON object")
    unknown = sorted(set(data) - set(PROPOSE_SPEC_FIELDS))
    if unknown:
        raise ValueError("unknown candidate spec fields: " + ", ".join(unknown))
    changes = data.get("changes")
    if not isinstance(changes, list) or not changes:
        raise ValueError("candidate spec requires a non-empty changes list")
    evidence_refs = data.get("evidence_refs")
    if isinstance(evidence_refs, str) or not isinstance(evidence_refs, (list, tuple)) \
            or not evidence_refs:
        raise ValueError("candidate spec requires a non-empty evidence_refs list")
    spec_base = str(data.get("base_revision") or "").strip()
    cli_base = str(base_revision or "").strip()
    if spec_base and cli_base and spec_base != cli_base:
        raise ValueError("base_revision in the spec and --base-revision disagree")
    candidate = build_candidate(
        candidate_id=data.get("candidate_id"),
        kind=data.get("kind"),
        changes=changes,
        hypothesis=data.get("hypothesis"),
        evidence_refs=evidence_refs,
        author=data.get("author"),
        source_root=repo_root,
        base_revision=cli_base or spec_base,
        risk=data.get("risk", "low"),
        created_at=data.get("created_at", ""),
    )
    path = save_candidate(candidate, workspace)
    return {"candidate": candidate_to_dict(candidate), "candidate_id": candidate.candidate_id,
            "candidate_path": str(path), "content_hash": candidate.content_hash}


# ---------------------------------------------------------------------------
# CLI helper (human-operated; tests drive the same functions)
# ---------------------------------------------------------------------------
def _print(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m partner.evolution.rsi_gate",
        description="Human approval / promotion / rollback for the minimal RSI prototype.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    propose = sub.add_parser(
        "propose", help="validate a JSON candidate spec and save a content-hashed candidate")
    propose.add_argument("--workspace", required=True)
    propose.add_argument("--repo", "--repo-root", "--source", dest="repo", required=True)
    propose.add_argument("--spec", required=True, help="JSON file with the candidate fields")
    propose.add_argument("--base-revision", "--base", dest="base_revision", default="")

    approve = sub.add_parser("approve", help="record a human approval or rejection")
    approve.add_argument("--workspace", required=True)
    approve.add_argument("--candidate", required=True)
    approve.add_argument("--evidence-hash", required=True)
    approve.add_argument("--reviewer", required=True)
    approve.add_argument("--reason", required=True)
    approve.add_argument("--decision", choices=VALID_APPROVAL_DECISIONS, default="approve")

    protect = sub.add_parser("protected-review", help="record the protected-file review")
    protect.add_argument("--workspace", required=True)
    protect.add_argument("--candidate", required=True)
    protect.add_argument("--evidence-hash", required=True)
    protect.add_argument("--reviewer", required=True)
    protect.add_argument("--reason", required=True)

    verify = sub.add_parser("verify", help="run the deterministic verifier")
    verify.add_argument("--workspace", required=True)
    verify.add_argument("--candidate", required=True)
    verify.add_argument("--source", required=True)
    verify.add_argument("--checks", required=True, help="JSON file: [{name, argv, timeout}]")
    verify.add_argument("--timeout", type=int, default=60)

    promote = sub.add_parser("promote", help="run the promotion gate")
    promote.add_argument("--workspace", required=True)
    promote.add_argument("--candidate", required=True)
    promote.add_argument("--repo", required=True)
    promote.add_argument("--actor", default="promotion-gate")

    rollback = sub.add_parser("rollback", help="roll back a promotion")
    rollback.add_argument("--workspace", required=True)
    rollback.add_argument("--candidate", required=True)
    rollback.add_argument("--repo", required=True)
    rollback.add_argument("--actor", default="rollback")

    status = sub.add_parser("status", help="show candidate / evidence / gate state")
    status.add_argument("--workspace", required=True)
    status.add_argument("--candidate", required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "propose":
            result = propose_candidate(args.workspace, args.repo, args.spec,
                                       base_revision=args.base_revision)
            _print({key: result[key] for key in
                    ("candidate", "candidate_id", "candidate_path", "content_hash")})
        elif args.command == "approve":
            result = record_approval(
                args.workspace, args.candidate, args.evidence_hash, reviewer=args.reviewer,
                decision=args.decision, reason=args.reason)
            _print({"approval": result["approval"], "approval_hash": result["approval_hash"],
                    "ledger": result["ledger"]})
        elif args.command == "protected-review":
            result = record_protected_review(
                args.workspace, args.candidate, args.evidence_hash, reviewer=args.reviewer,
                reason=args.reason)
            _print({"review": result["review"], "protected_review_hash": result["protected_review_hash"],
                    "ledger": result["ledger"]})
        elif args.command == "verify":
            checks = json.loads(Path(args.checks).read_text(encoding="utf-8"))
            candidate = load_candidate(args.candidate, args.workspace)
            result = verify_candidate(candidate, workspace=args.workspace, source_root=args.source,
                                      checks=checks, timeout=args.timeout)
            _print({key: result[key] for key in
                    ("status", "passed", "reason", "evidence_hash", "evidence_path")})
        elif args.command == "promote":
            _print(promote_candidate(args.workspace, args.candidate, repo_root=args.repo,
                                     actor=args.actor))
        elif args.command == "rollback":
            _print(rollback_promotion(args.workspace, args.candidate, repo_root=args.repo,
                                      actor=args.actor))
        elif args.command == "status":
            _print(candidate_status(args.workspace, args.candidate))
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI reports the failure and exits non-zero
        print(f"rsi_gate: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


__all__ = [
    "GateIntegrityError", "record_approval", "record_protected_review",
    "latest_approval", "latest_protected_review", "promote_candidate", "rollback_lookup",
    "rollback_promotion", "candidate_status", "decisions_path", "rollbacks_path", "main",
    "propose_candidate", "PROPOSE_SPEC_FIELDS",
]

if __name__ == "__main__":  # pragma: no cover - manual CLI entry
    raise SystemExit(main())
