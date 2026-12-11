"""Risk-tiered approval state machine for change artifacts.

States: proposed -> approved/rejected; approved -> applied -> rolled_back.
Transitions are appended to a hash-chained ledger; an invalid transition is
rejected, so an artifact cannot be silently applied without approval.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

APPROVAL_REL = Path("state") / "evolution" / "approvals.jsonl"
STATES = ("proposed", "approved", "rejected", "applied", "rolled_back")
TRANSITIONS = {
    "proposed": {"approved", "rejected"},
    "approved": {"applied"},
    "applied": {"rolled_back"},
    "rejected": set(),
    "rolled_back": set(),
}


def _path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser() / APPROVAL_REL


def _last_hash(path: Path) -> str:
    if not path.is_file():
        return ""
    for line in reversed(path.read_text(encoding="utf-8", errors="replace").splitlines()):
        try:
            return str(json.loads(line).get("hash") or "")
        except ValueError:
            continue
    return ""


def latest_state(workspace: str | Path, artifact_id: str) -> Optional[Dict[str, Any]]:
    path = _path(workspace)
    if not path.is_file():
        return None
    for line in reversed(path.read_text(encoding="utf-8", errors="replace").splitlines()):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if str(row.get("artifact_id") or "") == str(artifact_id):
            return row
    return None


def transition(workspace: str | Path, artifact_id: str, target: str, *,
               actor: str = "", reason: str = "",
               evidence_refs: Optional[list] = None) -> Dict[str, Any]:
    target = str(target or "").strip().lower()
    if target not in STATES:
        return {"ok": False, "reason": f"unknown state: {target}"}
    current = latest_state(workspace, artifact_id)
    current_state = str((current or {}).get("state") or "proposed")
    if target == current_state:
        return {"ok": True, "state": current, "noop": True}
    if target not in TRANSITIONS.get(current_state, set()):
        return {"ok": False, "reason": f"invalid transition {current_state} -> {target}"}
    path = _path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "artifact_id": str(artifact_id),
        "from": current_state,
        "state": target,
        "actor": str(actor)[:120],
        "reason": str(reason)[:500],
        "evidence_refs": [str(value) for value in (evidence_refs or [])][:10],
        "prev_hash": _last_hash(path),
    }
    row["hash"] = hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"ok": True, "state": row}


def approve(workspace: str | Path, artifact_id: str, **kwargs: Any) -> Dict[str, Any]:
    return transition(workspace, artifact_id, "approved", **kwargs)


def reject(workspace: str | Path, artifact_id: str, **kwargs: Any) -> Dict[str, Any]:
    return transition(workspace, artifact_id, "rejected", **kwargs)


def mark_applied(workspace: str | Path, artifact_id: str, **kwargs: Any) -> Dict[str, Any]:
    return transition(workspace, artifact_id, "applied", **kwargs)


def rollback(workspace: str | Path, artifact_id: str, **kwargs: Any) -> Dict[str, Any]:
    return transition(workspace, artifact_id, "rolled_back", **kwargs)


__all__ = ["APPROVAL_REL", "STATES", "TRANSITIONS", "approve", "latest_state",
           "mark_applied", "reject", "rollback", "transition"]
