"""Recovery/rollback readiness inspection (read-only)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def recovery_status(workspace: str | Path) -> dict[str, Any]:
    ws = Path(workspace).expanduser()
    backups_dir = ws / "backups"
    backups = []
    if backups_dir.is_dir():
        for child in sorted(backups_dir.iterdir(), key=lambda p: p.name, reverse=True)[:10]:
            if child.is_dir():
                backups.append({"name": child.name, "files": sum(1 for _ in child.rglob("*") if _.is_file())})
    jobs_dir = ws / "state" / "application" / "jobs"
    stale: list[dict[str, Any]] = []
    running = 0
    if jobs_dir.is_dir():
        for path in sorted(jobs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:200]:
            data = _read_json(path)
            status = str(data.get("status") or "")
            if status in {"running", "queued"}:
                running += 1
                updated = str(data.get("updated_at") or "")
                stale.append({"job_id": str(data.get("job_id") or path.stem), "status": status,
                              "updated_at": updated})
    cua_state = _read_json(ws / "state" / "cua" / "state.json")
    pending_cua = sum(1 for a in (cua_state.get("actions") or {}).values()
                      if isinstance(a, dict) and a.get("status") in {"pending_approval", "approved", "queued", "running"})
    plan: list[str] = []
    if running:
        plan.append("Restart executor/web via scripts/runtime/partner_start.sh; stale running jobs are recovered by lease reconciliation.")
    if backups:
        plan.append("Restore latest backup with data_platform backup restore into an isolated workspace first; verify hashes before replacing.")
    else:
        plan.append("No workspace backup found: run the backup CLI before upgrades/risky changes.")
    if pending_cua:
        plan.append("Pending CUA actions: restart the local bridge/supervisor; manual approvals are preserved with no expiry in current version.")
    return {
        "schema_version": 1,
        "workspace": str(ws),
        "backups": backups,
        "latest_backup": backups[0]["name"] if backups else "",
        "running_jobs": running,
        "active_jobs_sample": stale[:5],
        "pending_cua_actions": pending_cua,
        "rollback_plan": plan,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


__all__ = ["recovery_status"]
