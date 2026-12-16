"""User-only approval path for protocol rules and the too-brief rubric (T10).

Agent code may propose rules but must never approve them: this module is called
only by the authenticated `/api/review/rules/approve` route or the user-facing
`scripts/review_cli.py rules-approve` command.  Approval writes the rule front
matter, bumps ``rules/protocol.json``, appends the protocol ledger and the
review audit chain.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from partner.protocol.rules import load_rules, protocol_state, rules_dir

RUBRIC_FILE = "rubric_too_brief.md"
RUBRIC_DRAFT = """# 太简略 rubric（草案，需用户批准）

一条直接回答被判为“足够”需同时满足：
1. 先给结论或直接答案；
2. 至少 3 句（解释/方案类），或问句本身只需 1–2 句时给出明确答案 + 一句依据；
3. 给出一句理由/依据/限制，而不是只堆结论；
4. 不含内部机制（JSON/mode/flow/路由/哈希/日志）。
"""
MAX_RULES = 30


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _audit(workspace: str | Path, event: str, payload: dict[str, Any]) -> None:
    # Use the hash-chained review audit so protocol approvals stay verifiable.
    from partner.evolution.review_store import append_audit

    append_audit(workspace, event, payload)


def list_rule_drafts(directory: str | Path | None = None,
                     workspace: str | Path | None = None) -> dict[str, Any]:
    """List rule drafts, approved/rejected state and the rubric state.

    ``directory`` overrides the rules folder (defaults to the repository
    ``rules/``); ``workspace`` tells where the review state (rubric, ledger)
    lives, so a temp/test workspace never reads the production rubric.
    """
    root = Path(directory) if directory else rules_dir()
    state = protocol_state(root)
    rules = []
    for rule in load_rules(root):
        entry = {**rule.as_dict(), "body": rule.body}
        try:
            front = _front_matter_dict(Path(rule.path).read_text(encoding="utf-8"))
        except OSError:
            front = {}
        entry["rejected_by"] = front.get("rejected_by", "")
        entry["rejected_at"] = front.get("rejected_at", "")
        entry["reject_reason"] = front.get("reject_reason", "")
        rules.append(entry)
    if workspace is not None:
        rubric_ws = Path(workspace)
    else:
        rubric_ws = Path(root).parent if root.name == "rules" else Path(root)
    rubric = _rubric_state(rubric_ws)
    return {"protocol_version": state["protocol_version"],
            "approved_rules": state["approved_rules"], "rules": rules,
            "rule_count": len(rules), "max_rules": MAX_RULES,
            "rubric": rubric}


def _front_matter_dict(text: str) -> dict[str, str]:
    """Read simple ``key: value`` pairs from a rule's front matter."""
    out: dict[str, str] = {}
    if not str(text or "").startswith("---"):
        return out
    for line in str(text).splitlines()[1:]:
        if line.strip() == "---":
            break
        if ":" in line:
            key, value = line.split(":", 1)
            out[key.strip()] = value.strip()
    return out


def _rules_root(workspace: str | Path) -> Path:
    ws = Path(workspace).expanduser().resolve()
    return rules_dir(ws)


def _rule_files(root: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for path in sorted(root.glob("*.md")):
        if path.name.lower() == "readme.md":
            continue
        meta = load_rules(root)
        for rule in meta:
            if Path(rule.path) == path:
                out[rule.id] = path
                break
    return out


def _update_front_matter(text: str, updates: dict[str, str]) -> str:
    if not text.startswith("---"):
        return text
    lines = text.splitlines()
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return text
    head = lines[1:end]
    keys = set()
    for index, line in enumerate(head):
        if ":" not in line:
            continue
        key = line.split(":", 1)[0].strip()
        if key in updates:
            head[index] = f"{key}: {updates[key]}"
            keys.add(key)
    for key, value in updates.items():
        if key not in keys:
            head.append(f"{key}: {value}")
    return "\n".join(["---", *head, "---", *lines[end + 1:]])


def _anchor_gate(workspace: Path, *, blocked_event: str, refused: str,
                 rules: Iterable[str]) -> dict[str, Any]:
    """T11 anchor gate: previously-fixed anchor cases must not regress.

    With no user-confirmed anchor labels yet this records an open/no-label
    status; it never fabricates a pass.  An explicit regression blocks the
    change; anchor infrastructure errors fail closed.
    """
    report: dict[str, Any] = {"status": "no_anchor"}
    try:
        from partner.evolution import protocol_experiment

        reports = {}
        regressed: list[str] = []
        for cid in ("misattached_artifact", "too_brief_reply"):
            path = workspace / "share/review/case_sets" / f"{cid}-v1.jsonl"
            if path.is_file():
                rep = protocol_experiment.anchor_regression(workspace, path)
                reports[cid] = rep
                regressed.extend(rep.get("regressed") or [])
        if regressed:
            _audit(workspace, blocked_event, {
                "reason": "anchor_regression", "regressed": regressed, "rules": list(rules)})
            raise ValueError(f"anchor regression would break fixed cases: {regressed}; {refused} refused")
        labeled = sum(int((rep or {}).get("n", 0)) - len((rep or {}).get("open") or []) for rep in reports.values())
        report = {"status": "ok" if labeled else "no_user_labels", "regressed": [], "reports": reports}
        return report
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 - anchor infrastructure failure fails closed
        _audit(workspace, blocked_event, {"reason": "anchor_error", "error": str(exc)})
        raise RuntimeError(f"anchor regression failed: {type(exc).__name__}: {exc}") from exc


def approve_rules(workspace: str | Path, rule_ids: Iterable[str], *, approver: str = "user",
                  note: str = "", directory: str | Path | None = None) -> dict[str, Any]:
    """Approve selected draft rules; bumps protocol version by 1 and writes ledger."""
    ws = Path(workspace).expanduser().resolve()
    root = Path(directory) if directory else _rules_root(ws)
    state_path = root / "protocol.json"
    state = protocol_state(root)
    approved = set(state["approved_rules"])
    wanted = [str(item).strip() for item in rule_ids if str(item).strip()]
    if not wanted:
        raise ValueError("rule_ids is required")
    rules = {rule.id: rule for rule in load_rules(root)}
    unknown = [rid for rid in wanted if rid not in rules]
    if unknown:
        raise ValueError(f"unknown rule ids: {unknown}")
    if len(rules) > MAX_RULES:
        raise ValueError(f"protocol has {len(rules)} rules > max {MAX_RULES}")
    changed = [rid for rid in wanted if rid not in approved or rules[rid].status != "approved"]
    if not changed:
        return {"ok": False, "changed": [], "protocol_version": state["protocol_version"],
                "reason": "already approved"}
    # T11 anchor gate: previously-fixed anchor cases must not regress (see _anchor_gate).
    anchor_report = _anchor_gate(ws, blocked_event="protocol.rules_approval_blocked",
                                 refused="approval", rules=changed)
    files = _rule_files(root)
    now = _now()
    for rid in changed:
        path = files.get(rid)
        if path is None:
            raise ValueError(f"rule file missing for {rid}")
        text = path.read_text(encoding="utf-8")
        path.write_text(_update_front_matter(text, {
            "status": "approved", "approved_by": str(approver or "user"),
            "approved_at": now, "rejected_by": "", "rejected_at": "",
            "reject_reason": ""}), encoding="utf-8")
        approved.add(rid)
    new_version = int(state["protocol_version"]) + 1
    new_approved = sorted(approved)
    history = list((state.get("raw") or {}).get("history") or [])
    record = {
        "version": new_version, "approved_rules": new_approved,
        "newly_approved": changed, "approved_by": str(approver or "user"),
        "approved_at": now, "note": str(note or ""),
        "rule_hashes": {rid: rules[rid].sha256 for rid in new_approved},
        "anchor_regression": anchor_report,
    }
    history.append(record)
    state_path.write_text(json.dumps({
        "protocol_version": new_version, "approved_rules": new_approved,
        "history": history}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # Protocol ledger (partner evolution ledger, append-only + external anchor).
    ledger_event: dict[str, Any] = {}
    try:
        from partner.evolution.ledger import append_event

        event = append_event(
            ws, event_type="governance.protocol_approval",
            subject_id=f"protocol:v{new_version}", project_id="partner",
            actor=str(approver or "user"),
            payload={"protocol_version": new_version, "rules": changed,
                     "rule_hashes": record["rule_hashes"], "note": str(note or ""),
                     "anchor_regression": anchor_report,
                     "source": "user_approval"},
            evidence_refs=(str(state_path),))
        ledger_event = {"event_id": event.get("event_id"),
                        "event_hash": event.get("event_hash")}
    except Exception as exc:  # noqa: BLE001 - ledger failure must not silently approve
        raise RuntimeError(f"protocol ledger write failed: {type(exc).__name__}: {exc}") from exc
    _audit(ws, "protocol.rules_approved", {
        "protocol_version": new_version, "rules": changed,
        "approved_by": str(approver or "user"), "rule_hashes": record["rule_hashes"],
        "anchor_regression": anchor_report, "ledger": ledger_event})
    _mark_items_needs_review(ws, new_version, reason="rules_approved")
    return {"ok": True, "changed": changed, "protocol_version": new_version,
            "approved_rules": new_approved, "rule_hashes": record["rule_hashes"],
            "anchor_regression": anchor_report,
            "ledger": ledger_event, "rule_count": len(rules), "max_rules": MAX_RULES}




def _mark_items_needs_review(workspace: str | Path, version: int, *, reason: str = "protocol_version_changed") -> int:
    """Version changed: mark labeled items needs_review and audit a reval request (no LLM)."""
    try:
        from partner.evolution import review_items

        if not review_items.items_exist(workspace):
            return 0
        n = review_items.mark_needs_review(workspace)
        if n:
            try:
                from partner.evolution.review_store import append_audit

                append_audit(workspace, "review.reval_requested", {
                    "protocol_version": int(version), "items": n, "reason": reason,
                    "actor": "system"})
            except Exception:  # noqa: BLE001
                pass
        return n
    except Exception:  # noqa: BLE001
        return 0

def reject_rules(workspace: str | Path, rule_ids: Iterable[str], *, actor: str = "user",
                 reason: str = "", directory: str | Path | None = None) -> dict[str, Any]:
    """User-only: reject rule drafts, or revoke already-approved rules.

    Rejected rules keep their text (never deleted) and stay out of
    ``protocol.json``'s approved list.  Revoking an approved rule bumps the
    protocol version by 1, records the revocation in the protocol history and
    writes the ledger + hash-chained review audit.
    """
    ws = Path(workspace).expanduser().resolve()
    root = Path(directory) if directory else _rules_root(ws)
    state_path = root / "protocol.json"
    state = protocol_state(root)
    approved = set(state["approved_rules"])
    wanted = [str(item).strip() for item in rule_ids if str(item).strip()]
    if not wanted:
        raise ValueError("rule_ids is required")
    rules = {rule.id: rule for rule in load_rules(root)}
    unknown = [rid for rid in wanted if rid not in rules]
    if unknown:
        raise ValueError(f"unknown rule ids: {unknown}")
    changed = [rid for rid in wanted if rules[rid].status != "rejected" or rid in approved]
    if not changed:
        return {"ok": False, "changed": [], "rejected": [], "revoked": [],
                "protocol_version": state["protocol_version"],
                "approved_rules": state["approved_rules"], "reason": "already rejected"}
    revoked = [rid for rid in changed if rid in approved]
    # T11 anchor gate applies to revocations too: removing an approved rule must
    # not regress previously-fixed anchor cases (same gate as approve_rules).
    anchor_report: dict[str, Any] = {"status": "not_applicable"}
    if revoked:
        anchor_report = _anchor_gate(ws, blocked_event="protocol.rules_rejection_blocked",
                                     refused="revocation", rules=revoked)
    files = _rule_files(root)
    now = _now()
    reason_text = str(reason or "")[:300]
    for rid in changed:
        path = files.get(rid)
        if path is None:
            raise ValueError(f"rule file missing for {rid}")
        text = path.read_text(encoding="utf-8")
        path.write_text(_update_front_matter(text, {
            "status": "rejected", "rejected_by": str(actor or "user"),
            "rejected_at": now, "reject_reason": reason_text}), encoding="utf-8")
    new_version = int(state["protocol_version"]) + (1 if revoked else 0)
    new_approved = sorted(approved - set(revoked))
    history = list((state.get("raw") or {}).get("history") or [])
    if revoked:
        history.append({"version": new_version, "revoked_rules": revoked,
                        "rejected_rules": [rid for rid in changed if rid not in revoked],
                        "approved_rules": new_approved, "rejected_by": str(actor or "user"),
                        "rejected_at": now, "reason": reason_text,
                        "anchor_regression": anchor_report})
    state_path.write_text(json.dumps({
        "protocol_version": new_version, "approved_rules": new_approved,
        "history": history}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ledger_event: dict[str, Any] = {}
    try:
        from partner.evolution.ledger import append_event

        event = append_event(
            ws,
            event_type=("governance.protocol_revocation" if revoked else "governance.protocol_rejection"),
            subject_id=f"protocol:v{new_version}", project_id="partner",
            actor=str(actor or "user"),
            payload={"protocol_version": new_version, "rejected_rules": changed,
                     "revoked_rules": revoked, "reason": reason_text,
                     "anchor_regression": anchor_report,
                     "source": "user_rejection"},
            evidence_refs=(str(state_path),))
        ledger_event = {"event_id": event.get("event_id"), "event_hash": event.get("event_hash")}
    except Exception as exc:  # noqa: BLE001 - ledger failure must not silently reject
        raise RuntimeError(f"protocol ledger write failed: {type(exc).__name__}: {exc}") from exc
    _audit(ws, "protocol.rules_rejected", {
        "protocol_version": new_version, "rules": changed, "revoked": revoked,
        "rejected_by": str(actor or "user"), "reason": reason_text,
        "anchor_regression": anchor_report, "ledger": ledger_event})
    return {"ok": True, "changed": changed, "rejected": changed, "revoked": revoked,
            "protocol_version": new_version, "approved_rules": new_approved,
            "anchor_regression": anchor_report,
            "ledger": ledger_event, "reason": reason_text}


def _rubric_paths(workspace: str | Path) -> tuple[Path, Path]:
    ws = Path(workspace).expanduser().resolve()
    review = ws / "share/review"
    return review / RUBRIC_FILE, review / "rubric_approval.json"


def _rubric_state(workspace: str | Path) -> dict[str, Any]:
    md, approval = _rubric_paths(workspace)
    state: dict[str, Any] = {"status": "proposed", "approved_by": None,
                             "approved_at": None, "sha256": None, "path": str(md)}
    if approval.is_file():
        try:
            state.update(json.loads(approval.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    if md.is_file():
        state["sha256"] = _sha(md.read_text(encoding="utf-8"))
    return state


def ensure_rubric(workspace: str | Path) -> dict[str, Any]:
    ws = Path(workspace).expanduser().resolve()
    md, approval = _rubric_paths(ws)
    md.parent.mkdir(parents=True, exist_ok=True)
    if not md.is_file():
        md.write_text(RUBRIC_DRAFT, encoding="utf-8")
    state = _rubric_state(ws)
    if not approval.is_file():
        approval.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return state


def approve_rubric(workspace: str | Path, *, approver: str = "user",
                   note: str = "") -> dict[str, Any]:
    ws = Path(workspace).expanduser().resolve()
    state = ensure_rubric(ws)
    if state.get("status") == "approved":
        return {"ok": False, "reason": "already approved", "rubric": state}
    md, approval = _rubric_paths(ws)
    now = _now()
    record = {"status": "approved", "approved_by": str(approver or "user"),
              "approved_at": now, "sha256": _sha(md.read_text(encoding="utf-8")),
              "note": str(note or ""), "path": str(md)}
    approval.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ledger_event: dict[str, Any] = {}
    try:
        from partner.evolution.ledger import append_event

        event = append_event(ws, event_type="governance.rubric_approval",
                             subject_id="rubric:too_brief_reply", project_id="partner",
                             actor=str(approver or "user"),
                             payload={"sha256": record["sha256"], "note": str(note or "")},
                             evidence_refs=(str(md),))
        ledger_event = {"event_id": event.get("event_id"), "event_hash": event.get("event_hash")}
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"rubric ledger write failed: {type(exc).__name__}: {exc}") from exc
    _audit(ws, "protocol.rubric_approved", {"approved_by": str(approver or "user"),
                                            "sha256": record["sha256"], "ledger": ledger_event})
    return {"ok": True, "rubric": record, "ledger": ledger_event}


def reject_rubric(workspace: str | Path, *, actor: str = "user", reason: str = "") -> dict[str, Any]:
    """User-only: reject the rubric, or revoke an approved rubric."""
    ws = Path(workspace).expanduser().resolve()
    state = ensure_rubric(ws)
    if state.get("status") == "rejected":
        return {"ok": False, "reason": "already rejected", "rubric": state}
    md, approval = _rubric_paths(ws)
    now = _now()
    record = {"status": "rejected", "rejected_by": str(actor or "user"),
              "rejected_at": now, "reason": str(reason or "")[:300],
              "sha256": _sha(md.read_text(encoding="utf-8")), "path": str(md)}
    approval.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ledger_event: dict[str, Any] = {}
    try:
        from partner.evolution.ledger import append_event

        event = append_event(ws, event_type="governance.rubric_rejection",
                             subject_id="rubric:too_brief_reply", project_id="partner",
                             actor=str(actor or "user"),
                             payload={"sha256": record["sha256"], "reason": record["reason"]},
                             evidence_refs=(str(md),))
        ledger_event = {"event_id": event.get("event_id"), "event_hash": event.get("event_hash")}
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"rubric ledger write failed: {type(exc).__name__}: {exc}") from exc
    _audit(ws, "protocol.rubric_rejected", {"rejected_by": str(actor or "user"),
                                            "sha256": record["sha256"], "reason": record["reason"],
                                            "ledger": ledger_event})
    return {"ok": True, "rubric": record, "ledger": ledger_event}


__all__ = ["approve_rules", "approve_rubric", "ensure_rubric", "list_rule_drafts",
           "reject_rubric", "reject_rules", "MAX_RULES", "RUBRIC_DRAFT"]
