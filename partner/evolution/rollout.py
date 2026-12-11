"""Feature flags / cohort rollout + rollback for risky change artifacts.

Flags are stored in a workspace JSON file and evaluated deterministically by
cohort bucket, so a high-risk feature/docs change can be enabled for a small
cohort first and disabled quickly.  Rollback combines the approval state machine
(applied -> rolled_back) with disabling the associated flag and recording a
hash-chained receipt.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

from partner.evolution.approval import latest_state, rollback as approval_rollback

FLAGS_REL = Path("state") / "evolution" / "feature_flags.json"
ROLLBACK_REL = Path("state") / "evolution" / "rollbacks.jsonl"


def _path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser() / FLAGS_REL


def _load(workspace: str | Path) -> Dict[str, Any]:
    path = _path(workspace)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(workspace: str | Path, flags: Dict[str, Any]) -> None:
    path = _path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(flags, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def set_flag(workspace: str | Path, flag: str, *, enabled: bool = True,
             cohort: str = "", rollout_percent: int = 100,
             artifact_id: str = "", reason: str = "") -> Dict[str, Any]:
    flag = str(flag or "").strip()
    if not flag:
        return {"ok": False, "reason": "flag name required"}
    percent = max(0, min(100, int(rollout_percent)))
    flags = _load(workspace)
    flags[flag] = {
        "enabled": bool(enabled),
        "cohort": str(cohort or ""),
        "rollout_percent": percent,
        "artifact_id": str(artifact_id or ""),
        "reason": str(reason or "")[:300],
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _save(workspace, flags)
    return {"ok": True, "flag": flag, "config": flags[flag]}


def disable_flag(workspace: str | Path, flag: str, *, reason: str = "") -> Dict[str, Any]:
    return set_flag(workspace, flag, enabled=False, rollout_percent=0, reason=reason)


def list_flags(workspace: str | Path, cohort: str = "") -> Dict[str, Any]:
    """Return flag configs plus the current cohort's enabled decision."""

    flags = _load(workspace)
    result = {}
    for flag, config in flags.items():
        if not isinstance(config, dict):
            continue
        result[flag] = {**config, "enabled_for_cohort": is_enabled(workspace, flag, cohort)}
    return result


def is_enabled(workspace: str | Path, flag: str, cohort: str = "") -> bool:
    config = _load(workspace).get(str(flag or ""))
    if not isinstance(config, dict) or not config.get("enabled"):
        return False
    required_cohort = str(config.get("cohort") or "")
    if required_cohort and required_cohort != str(cohort or ""):
        return False
    percent = int(config.get("rollout_percent") or 0)
    if percent >= 100:
        return True
    if percent <= 0:
        return False
    bucket = int(hashlib.sha256(f"{flag}:{cohort}".encode("utf-8")).hexdigest()[:8], 16) % 100
    return bucket < percent


def rollback_feature(workspace: str | Path, artifact_id: str, *, flag: str = "",
                     reason: str = "", actor: str = "") -> Dict[str, Any]:
    """Disable the flag (if any) and move applied artifact to rolled_back."""

    current = latest_state(workspace, artifact_id)
    if not current or str(current.get("state") or "") != "applied":
        return {"ok": False, "reason": "artifact is not in applied state"}
    disabled = disable_flag(workspace, flag, reason=reason) if flag else {"ok": True}
    transition = approval_rollback(workspace, artifact_id, actor=actor, reason=reason)
    row = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "artifact_id": str(artifact_id),
           "flag": str(flag), "flag_disabled": bool(disabled.get("ok")),
           "approval": transition.get("state"), "reason": str(reason)[:300]}
    path = Path(workspace).expanduser() / ROLLBACK_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"ok": bool(transition.get("ok")), "rollback": row}


__all__ = ["FLAGS_REL", "ROLLBACK_REL", "disable_flag", "is_enabled", "list_flags",
           "rollback_feature", "set_flag"]
