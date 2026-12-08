"""Stalled-job attribution — turn "stuck forever" into a named reason.

Before this module the worker had exactly one way to describe a hung job:
``stale_job_swept:no worker update for Ns``, applied uniformly after a 30-minute
threshold.  A job that could never be claimed (wrong flow_type, no worker alive
at all) and a job that was claimed but whose lease expired both produced the
same string, so an operator could not tell "restart the worker" from "fix the
flow registration" from "the process died mid-run".

Four reasons are distinguishable from persisted state alone, all deterministic:

``no_worker``        no event_worker process is alive — nothing can be claimed
``unknown_flow``      ``flow_type`` is not in the registry, so no worker will ever
                     accept this job however long it waits
``lease_expired``    a worker took the lease and stopped renewing it
``cancel_pending``   cancellation was requested but never serviced
``stale_no_update``  the job is live but its record has not moved for the threshold
``unknown``          none of the above holds; needs a human

Read-only by default: ``diagnose`` never mutates a job.  ``attribute`` returns
the reason string for callers that do mutate (the worker's sweep uses it so the
swept job carries a reason instead of a shrug).
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

ACTIVE = {"queued", "dispatched", "running"}
DEFAULT_THRESHOLD_S = 1800.0


def _get(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    return getattr(row, key, default)


# The production process is ``partner.runtime.shared_worker`` (six slots);
# ``event_worker`` is the module it drives.  Looking only for the latter
# reported ``no_worker`` while six healthy workers were running — the probe
# must name both, and must not count itself.
_WORKER_PROCESS_PATTERN = "shared_worker|event_worker"


def worker_alive() -> bool:
    """Is any event/shared worker running on this host?"""
    try:
        out = subprocess.run(["pgrep", "-af", _WORKER_PROCESS_PATTERN],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    for line in out.stdout.splitlines():
        text = line.strip()
        if not text or "pgrep" in text or "stall_attribution" in text:
            continue
        return True
    return False


def registry_names(workspace: str = "") -> set[str]:
    try:
        from partner.kernel.ports import flow_registry as build_flow_registry
        return set(build_flow_registry(workspace or None).names())
    except Exception:  # noqa: BLE001 - attribution must not fail closed
        return set()


def attribute(row: Any, *, names: Iterable[str] | None = None,
              has_worker: bool = True, now: float | None = None,
              threshold_s: float = DEFAULT_THRESHOLD_S) -> str:
    """Reason code for one job record.  Pure function of the record + context."""
    now = time.time() if now is None else now
    # Environment-level cause first: with no worker alive every queued job is
    # unexplained by any per-job field, and the only actionable response is to
    # start one.  Reporting "cancel_pending" for a job no worker can even read
    # would send the operator after the wrong thing.
    if not has_worker:
        return "no_worker"
    if int(_get(row, "cancel_requested", 0) or 0) == 1:
        return "cancel_pending"
    flow_type = str(_get(row, "flow_type", "") or "")
    if names is not None and flow_type and flow_type not in set(names):
        return "unknown_flow"
    expiry = _get(row, "lease_expiry")
    status = str(_get(row, "status", "") or "")
    if expiry and float(expiry) < now and status in {"dispatched", "running"}:
        return "lease_expired"
    updated = str(_get(row, "updated_at", "") or "")
    if updated:
        try:
            ts = datetime.fromisoformat(updated.replace("Z", "+00:00")).timestamp()
            if (now - ts) > threshold_s:
                return "stale_no_update"
        except (TypeError, ValueError):
            return "unknown"
    return "unknown"


def _jobs(workspace: str) -> list[tuple[Path, dict[str, Any]]]:
    directory = Path(workspace) / "state" / "application" / "jobs"
    if not directory.exists():
        return []
    out: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(value, dict):
            out.append((path, value))
    return out


def diagnose(workspace: str, *, threshold_s: float = DEFAULT_THRESHOLD_S,
             has_worker: bool | None = None) -> dict[str, Any]:
    """Classify every non-terminal job.  Never mutates anything."""
    names = registry_names(workspace)
    alive = worker_alive() if has_worker is None else bool(has_worker)
    rows: list[dict[str, Any]] = []
    buckets: dict[str, int] = {}
    for path, job in _jobs(workspace):
        status = str(job.get("status") or "")
        if status not in ACTIVE:
            continue
        reason = attribute(job, names=names, has_worker=alive, threshold_s=threshold_s)
        buckets[reason] = buckets.get(reason, 0) + 1
        rows.append({
            "job_id": str(job.get("job_id") or path.stem),
            "flow_type": str(job.get("flow_type") or ""),
            "status": status,
            "assigned_instance": str(job.get("assigned_instance") or ""),
            "updated_at": str(job.get("updated_at") or ""),
            "age_s": _age(job),
            "stall_reason": reason,
            "error": str(job.get("error") or "")[:200],
        })
    rows.sort(key=lambda r: (-(r["age_s"] or 0)))
    return {"workspace": str(workspace), "worker_alive": alive,
            "flow_types_known": len(names), "active_jobs": len(rows),
            "reasons": buckets, "jobs": rows,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00")}


def _age(job: dict[str, Any]) -> float | None:
    updated = str(job.get("updated_at") or "")
    if not updated:
        return None
    try:
        return round(time.time() - datetime.fromisoformat(
            updated.replace("Z", "+00:00")).timestamp(), 1)
    except (TypeError, ValueError):
        return None


def write_report(workspace: str, *, threshold_s: float = DEFAULT_THRESHOLD_S,
                 has_worker: bool | None = None, stamp: str = "") -> Path:
    result = diagnose(workspace, threshold_s=threshold_s, has_worker=has_worker)
    stamp = stamp or time.strftime("%Y%m%d")
    out = Path(workspace) / "state" / "evolution_regression" / ("stall_report_%s.json" % stamp)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def _cli() -> int:
    import argparse
    parser = argparse.ArgumentParser(description="attribute stalled event jobs")
    parser.add_argument("--workspace", default=os.environ.get("PARTNER_WORKSPACE", ""))
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD_S)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    if not args.workspace:
        parser.error("--workspace or PARTNER_WORKSPACE is required")
    result = diagnose(args.workspace, threshold_s=args.threshold)
    if args.write:
        result["report_path"] = str(write_report(args.workspace, threshold_s=args.threshold))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
