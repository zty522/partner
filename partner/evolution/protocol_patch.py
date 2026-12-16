"""T10 rule-patch proposal + user approval for supported cf-gate experiments.

Agent code may propose a patch (diff) when a T8/T9 verdict is ``supported``; only
the authenticated `/api/review/patches/<id>/approve` route or
``review_cli.py patch-approve`` may apply it.  Applying a patch bumps the
protocol version, writes the evolution ledger, and first runs the T11 anchor
regression gate.
"""
from __future__ import annotations

import difflib
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from partner.protocol.rules import protocol_state, rules_dir

PATCH_DIR = "patches"
CLAIM_TARGETS = {
    "misattached-artifact-v1": "artifact_policy.md",
    "too-brief-reply-v1": "reply_shape.md",
}
CLAIM_TEXT = {
    "misattached-artifact-v1": (
        "\n6. 仅在用户明确要求文件/下载/报告时才附产物；外部检索/调研本身不自动附产物"
        "（由 cf-gate 三臂实验 misattached-artifact-v1 supported 支持）。\n"),
    "too-brief-reply-v1": (
        "\n6. 普通解释/方案类回答至少 3 句，先结论、再给一句依据/限制"
        "（由 cf-gate 三臂实验 too-brief-reply-v1 supported 支持）。\n"),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _root(workspace: str | Path) -> Path:
    ws = Path(workspace).expanduser().resolve()
    candidate = ws / "rules"
    return candidate if candidate.is_dir() else rules_dir()


def _patch_dir(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / "share/review" / PATCH_DIR


def _audit(workspace: str | Path, event: str, payload: Mapping[str, Any]) -> None:
    from partner.evolution.review_store import append_audit

    append_audit(workspace, event, dict(payload))


def propose_rule_patch(workspace: str | Path, experiment: Mapping[str, Any], *,
                       rule_dir: str | Path | None = None) -> dict[str, Any]:
    """Create a proposed diff for a supported experiment; never applies it."""
    verdict = str((experiment.get("verdict") or {}).get("verdict") or "")
    label = experiment.get("label") or {}
    claim_id = str(label.get("claim_id") or (experiment.get("contract") or {}).get("claim_id") or "")
    if verdict != "supported" or not label.get("final", False):
        return {"status": "no_patch", "reason": f"verdict={verdict or 'missing'} final={bool(label.get('final'))}",
                "claim_id": claim_id}
    target = CLAIM_TARGETS.get(claim_id)
    if not target:
        return {"status": "no_patch", "reason": f"no rule target for claim {claim_id}", "claim_id": claim_id}
    root = Path(rule_dir) if rule_dir else _root(workspace)
    source = root / target
    if not source.is_file():
        return {"status": "no_patch", "reason": f"rule file missing: {source}", "claim_id": claim_id}
    before = source.read_text(encoding="utf-8")
    addition = CLAIM_TEXT[claim_id]
    if addition.strip() in before:
        return {"status": "no_patch", "reason": "rule clause already present", "claim_id": claim_id}
    after = before.rstrip() + "\n" + addition
    diff = "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                       fromfile=f"a/rules/{target}", tofile=f"b/rules/{target}"))
    patch_id = "patch_" + _sha(claim_id + diff)[:12]
    target_dir = _patch_dir(workspace) / patch_id
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "proposal.md").write_text(after, encoding="utf-8")
    (target_dir / "patch.diff").write_text(diff, encoding="utf-8")
    meta = {
        "patch_id": patch_id, "claim_id": claim_id, "target": target,
        "base_sha256": _sha(before), "proposed_sha256": _sha(after),
        "diff_sha256": _sha(diff), "verdict": verdict, "effect": experiment.get("verdict", {}).get("effect"),
        "label": {k: label.get(k) for k in ("claim_id", "final", "label_source", "n", "arms", "cost")},
        "status": "proposed", "created_by": "agent_proposal", "created_at": _now(),
        "approved_by": None, "approved_at": None,
    }
    (target_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _audit(workspace, "protocol.patch_proposed", {"patch_id": patch_id, "claim_id": claim_id,
                                                  "target": target, "verdict": verdict})
    return {"status": "proposed", **meta, "diff": diff, "dir": str(target_dir)}


def list_patches(workspace: str | Path) -> list[dict[str, Any]]:
    root = _patch_dir(workspace)
    out: list[dict[str, Any]] = []
    if not root.is_dir():
        return out
    for path in sorted(root.iterdir()):
        meta_path = path / "meta.json"
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                meta["diff"] = (path / "patch.diff").read_text(encoding="utf-8") if (path / "patch.diff").is_file() else ""
                out.append(meta)
            except (OSError, ValueError):
                continue
    return out


def approve_patch(workspace: str | Path, patch_id: str, *, approver: str = "user",
                  note: str = "", rule_dir: str | Path | None = None) -> dict[str, Any]:
    """User-only: apply a proposed patch after anchor regression, bump version +1."""
    ws = Path(workspace).expanduser().resolve()
    path = _patch_dir(ws) / str(patch_id)
    meta_path = path / "meta.json"
    if not meta_path.is_file():
        raise ValueError(f"unknown patch: {patch_id}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("status") == "approved":
        return {"ok": False, "reason": "already approved", "patch": meta}
    root = Path(rule_dir) if rule_dir else _root(ws)
    target = root / str(meta["target"])
    if not target.is_file():
        raise ValueError(f"rule target missing: {target}")
    current = target.read_text(encoding="utf-8")
    if _sha(current) != meta.get("base_sha256"):
        raise ValueError("rule changed since the patch was proposed; re-propose the patch")
    proposal = (path / "proposal.md").read_text(encoding="utf-8")
    # T11 anchor gate
    from partner.evolution import protocol_experiment

    reports: dict[str, Any] = {}
    regressed: list[str] = []
    for cid in ("misattached_artifact", "too_brief_reply"):
        cs = ws / "share/review/case_sets" / f"{cid}-v1.jsonl"
        if cs.is_file():
            rep = protocol_experiment.anchor_regression(ws, cs)
            reports[cid] = rep
            regressed.extend(rep.get("regressed") or [])
    if regressed:
        _audit(ws, "protocol.patch_approval_blocked", {"patch_id": patch_id, "reason": "anchor_regression",
                                                       "regressed": regressed})
        raise ValueError(f"anchor regression would break fixed cases: {regressed}; approval refused")
    target.write_text(proposal, encoding="utf-8")
    state = protocol_state(root)
    new_version = int(state["protocol_version"]) + 1
    history = list((state.get("raw") or {}).get("history") or [])
    history.append({"version": new_version, "patch_id": patch_id, "claim_id": meta.get("claim_id"),
                    "target": meta.get("target"), "proposed_sha256": meta.get("proposed_sha256"),
                    "approved_by": str(approver or "user"), "approved_at": _now(),
                    "note": str(note or ""), "anchor_regression": {"regressed": [], "reports": reports}})
    (root / "protocol.json").write_text(json.dumps({
        "protocol_version": new_version, "approved_rules": state["approved_rules"],
        "history": history}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    meta.update({"status": "approved", "approved_by": str(approver or "user"),
                 "approved_at": _now(), "protocol_version": new_version, "note": str(note or ""),
                 "rejected_by": None, "rejected_at": None, "reject_reason": ""})
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ledger_event: dict[str, Any] = {}
    try:
        from partner.evolution.ledger import append_event

        event = append_event(ws, event_type="governance.protocol_patch_approval",
                             subject_id=f"patch:{patch_id}", project_id="partner",
                             actor=str(approver or "user"),
                             payload={"patch_id": patch_id, "claim_id": meta.get("claim_id"),
                                      "target": meta.get("target"), "protocol_version": new_version,
                                      "proposed_sha256": meta.get("proposed_sha256"), "note": str(note or "")},
                             evidence_refs=(str(path / "patch.diff"),))
        ledger_event = {"event_id": event.get("event_id"), "event_hash": event.get("event_hash")}
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"protocol ledger write failed: {type(exc).__name__}: {exc}") from exc
    _audit(ws, "protocol.patch_approved", {"patch_id": patch_id, "protocol_version": new_version,
                                           "approved_by": str(approver or "user"), "ledger": ledger_event})
    try:
        from partner.evolution import review_items

        if review_items.items_exist(ws) and review_items.mark_needs_review(ws):
            from partner.evolution.review_store import append_audit

            append_audit(ws, "review.reval_requested", {
                "protocol_version": int(new_version), "items": len(review_items.load_items(ws)),
                "reason": "rule_patch_approved", "actor": "system"})
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "patch_id": patch_id, "protocol_version": new_version,
            "target": meta.get("target"), "ledger": ledger_event, "patch": meta}


def reject_patch(workspace: str | Path, patch_id: str, *, actor: str = "user",
                 reason: str = "") -> dict[str, Any]:
    """User-only: reject a proposed patch (never applies it; nothing changes).

    Rejecting a proposed patch is a pure decision record: the rule target is not
    touched, the protocol version does not change, and the proposal stays on
    disk.  An already-applied (approved) patch cannot be rejected this way: the
    rule text is already live, so the user should reject/revoke the rule or
    propose a new patch instead.
    """
    ws = Path(workspace).expanduser().resolve()
    path = _patch_dir(ws) / str(patch_id)
    meta_path = path / "meta.json"
    if not meta_path.is_file():
        raise ValueError(f"unknown patch: {patch_id}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("status") == "approved":
        raise ValueError("patch already approved and applied; reject/revoke the rule or propose a new patch instead")
    if meta.get("status") == "rejected":
        return {"ok": False, "reason": "already rejected", "patch": meta}
    now = _now()
    reason_text = str(reason or "")[:300]
    meta.update({"status": "rejected", "rejected_by": str(actor or "user"),
                 "rejected_at": now, "reject_reason": reason_text})
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ledger_event: dict[str, Any] = {}
    try:
        from partner.evolution.ledger import append_event

        event = append_event(ws, event_type="governance.protocol_patch_rejection",
                             subject_id=f"patch:{patch_id}", project_id="partner",
                             actor=str(actor or "user"),
                             payload={"patch_id": patch_id, "claim_id": meta.get("claim_id"),
                                      "target": meta.get("target"), "reason": reason_text},
                             evidence_refs=(str(path / "patch.diff"),))
        ledger_event = {"event_id": event.get("event_id"), "event_hash": event.get("event_hash")}
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"protocol ledger write failed: {type(exc).__name__}: {exc}") from exc
    _audit(ws, "protocol.patch_rejected", {"patch_id": patch_id, "rejected_by": str(actor or "user"),
                                           "reason": reason_text, "ledger": ledger_event})
    return {"ok": True, "patch_id": patch_id, "status": "rejected", "patch": meta,
            "ledger": ledger_event, "reason": reason_text}


__all__ = ["propose_rule_patch", "list_patches", "approve_patch", "reject_patch",
           "CLAIM_TARGETS", "CLAIM_TEXT"]
