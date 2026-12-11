"""Observer -> docs candidate pipeline.

Converts a routed docs signal into a validated docs candidate.  Public docs
candidates are never applied automatically: they are queued for approval.  The
observer still appends the local observation note itself; this module adds the
public-doc candidate generation/queue on top.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from partner.evolution.approval import (approve, latest_state, mark_applied,
                                        reject)
from partner.evolution.docs_proposal import apply_docs_patch, propose_docs_patch

QUEUE_REL = Path("state") / "evolution" / "docs_review" / "queue.jsonl"

# Conservative keyword -> existing public doc mapping.  No confident match means
# no public candidate (local observation is still written by the observer).
TARGETS = (
    (("canary", "回执", "quality", "stability"), "docs/rsi/evolution/flow-canary.md"),
    (("quick_action", "快速档"), "docs/rsi/interfaces/quick_action.md"),
    (("research_brief",), "docs/rsi/interfaces/research_brief.md"),
    (("用户信号", "变更路由", "router"), "docs/rsi/evolution/user-signals-and-change-router.md"),
    (("偏好", "审批", "灰度", "回滚"), "docs/rsi/evolution/preferences-and-approval.md"),
    (("observer", "观察进程", "反馈观察"), "docs/rsi/evolution/feedback-observer.md"),
)


def resolve_docs_target(text: str) -> Optional[str]:
    value = str(text or "").lower()
    for keywords, target in TARGETS:
        if any(str(keyword).lower() in value for keyword in keywords):
            return target
    return None


def queue_docs_candidate(workspace: str | Path, receipt: Dict[str, Any], *,
                         signal_id: str = "", proposal_id: str = "",
                         status: str = "proposed") -> Dict[str, Any]:
    row = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "docs_id": receipt.get("docs_id"),
        "signal_id": signal_id,
        "proposal_id": proposal_id,
        "target": receipt.get("target"),
        "title": receipt.get("title"),
        "ok": bool(receipt.get("ok")),
        "validation_ok": bool((receipt.get("validation") or {}).get("ok")),
        "status": status,
        "receipt_path": str((Path(workspace).expanduser() / "state/evolution/docs_proposals"
                             / f"{receipt.get('docs_id')}.json")),
    }
    path = Path(workspace).expanduser() / QUEUE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def list_queue(workspace: str | Path) -> List[Dict[str, Any]]:
    path = Path(workspace).expanduser() / QUEUE_REL
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def auto_docs_candidate(workspace: str | Path, repo_root: str | Path, *,
                        signal: Dict[str, Any], proposal: Dict[str, Any],
                        model_call: Optional[Callable[[str | Path, str], str]] = None,
                        validate: bool = True) -> Dict[str, Any]:
    target = resolve_docs_target(str(signal.get("summary") or ""))
    if not target:
        return {"ok": False, "reason": "no confident public docs target",
                "queued": False}
    try:
        receipt = propose_docs_patch(
            workspace, repo_root, signal=signal, proposal=proposal,
            target=target, model_call=model_call, validate=validate)
    except Exception as exc:  # noqa: BLE001 - observer must survive generator failure
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}", "queued": False}
    if not receipt.get("ok"):
        return {"ok": False, "reason": receipt.get("reason") or "docs candidate invalid",
                "receipt": receipt, "queued": False}
    row = queue_docs_candidate(workspace, receipt, signal_id=str(signal.get("id") or ""),
                               proposal_id=str(proposal.get("proposal_id") or ""))
    return {"ok": True, "receipt": receipt, "queue": row, "queued": True}


def latest_status(workspace: str | Path, docs_id: str) -> Optional[Dict[str, Any]]:
    for row in reversed(list_queue(workspace)):
        if str(row.get("docs_id") or "") == str(docs_id):
            return row
    return None


def decide_queued_docs(workspace: str | Path, repo_root: str | Path, docs_id: str, *,
                       decision: str, actor: str = "", reason: str = "",
                       commit: bool = False) -> Dict[str, Any]:
    row = latest_status(workspace, docs_id)
    if not row:
        return {"ok": False, "reason": "docs candidate not in approval queue"}
    if str(row.get("status") or "proposed") != "proposed":
        return {"ok": False, "reason": f"docs candidate already {row.get('status')}"}
    decision = str(decision or "").strip().lower()
    if decision == "rejected":
        result = reject(workspace, docs_id, actor=actor, reason=reason)
        queue_docs_candidate(workspace, {"docs_id": docs_id, "target": row.get("target"),
                                         "title": row.get("title"), "ok": False},
                             signal_id=str(row.get("signal_id") or ""),
                             proposal_id=str(row.get("proposal_id") or ""),
                             status="rejected")
        return {"ok": bool(result.get("ok")), "decision": "rejected"}
    if decision != "approved":
        return {"ok": False, "reason": "decision must be approved or rejected"}
    approved = approve(workspace, docs_id, actor=actor, reason=reason)
    if not approved.get("ok"):
        return {"ok": False, "reason": approved.get("reason") or "approval failed"}
    receipt_path = Path(str(row.get("receipt_path") or ""))
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "reason": f"receipt unreadable: {exc}"}
    applied = apply_docs_patch(workspace, repo_root, receipt, approved=True, commit=commit)
    if applied.get("applied"):
        mark_applied(workspace, docs_id, actor=actor, reason="public docs applied")
        queue_docs_candidate(workspace, {"docs_id": docs_id, "target": row.get("target"),
                                         "title": row.get("title"), "ok": True},
                             signal_id=str(row.get("signal_id") or ""),
                             proposal_id=str(row.get("proposal_id") or ""),
                             status="applied")
    return {"ok": bool(applied.get("applied")), "decision": "approved",
            "applied": applied}


__all__ = ["QUEUE_REL", "TARGETS", "auto_docs_candidate", "decide_queued_docs",
           "latest_status", "list_queue", "queue_docs_candidate",
           "resolve_docs_target"]
