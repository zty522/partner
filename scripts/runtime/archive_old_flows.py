#!/usr/bin/env python3
"""Optional, non-destructive archive for old terminal EventFlows.

The flow store keeps every flow ever written; on CPU-3 it grew to 496 files /
~200 MB, making the stale-flow sweep and backups heavier.  This tool *moves*
old terminal flow JSON files into an archive directory (default
``state/event_flows_archive/``); it never deletes files and never touches
running/active flows.  Dry-run is the default; pass ``--apply`` to move.

Usage:
  python scripts/runtime/archive_old_flows.py --workspace <ws> --older-than-days 30
  python scripts/runtime/archive_old_flows.py --workspace <ws> --older-than-days 30 --apply

The script is optional: the incremental sweep works without it.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from pathlib import Path

TERMINAL_FLOW_STATUSES = {"completed", "failed", "cancelled", "skipped"}
TERMINAL_JOB_STATUSES = {"completed", "failed", "cancelled"}


def _job_status(jobs_dir: Path, job_id: str) -> str:
    if not job_id:
        return "missing"
    path = jobs_dir / f"{job_id}.json"
    if not path.is_file():
        return "missing"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unknown"
    return str(payload.get("status") or "unknown")


def select_old_flows(workspace: str | Path, *, older_than_days: float,
                     now: float | None = None) -> list[dict]:
    """Return terminal, inactive flows older than the cutoff (read-only)."""

    root = Path(workspace).expanduser().resolve()
    flows_dir = root / "state/event_flows"
    jobs_dir = root / "state/application/jobs"
    stamp = time.time() if now is None else float(now)
    cutoff = stamp - max(0.0, float(older_than_days)) * 86400.0
    rows: list[dict] = []
    if not flows_dir.is_dir():
        return rows
    for path in sorted(flows_dir.glob("*.json")):
        try:
            stat = path.stat()
            if stat.st_mtime >= cutoff:
                continue
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if str(payload.get("status") or "") not in TERMINAL_FLOW_STATUSES:
            continue
        job_id = str(payload.get("task_id") or "")
        job_status = _job_status(jobs_dir, job_id)
        if job_status not in TERMINAL_JOB_STATUSES and job_status != "missing":
            continue  # an active Job still owns its flow
        rows.append({"path": path, "name": path.name, "mtime": stat.st_mtime,
                     "flow_id": str(payload.get("flow_id") or path.stem),
                     "status": str(payload.get("status") or ""),
                     "job_id": job_id, "job_status": job_status})
    return rows


def archive_old_flows(workspace: str | Path, *, older_than_days: float = 30,
                      apply: bool = False, archive_dir: str | Path | None = None,
                      now: float | None = None) -> dict:
    root = Path(workspace).expanduser().resolve()
    target_dir = Path(archive_dir) if archive_dir else root / "state/event_flows_archive"
    if not target_dir.is_absolute():
        target_dir = root / target_dir
    rows = select_old_flows(root, older_than_days=older_than_days, now=now)
    moved: list[dict] = []
    if apply and rows:
        target_dir.mkdir(parents=True, exist_ok=True)
        manifest = target_dir / "manifest.jsonl"
        for row in rows:
            destination = target_dir / row["name"]
            if destination.exists():
                destination = target_dir / f"{row['path'].stem}.{int(row['mtime'])}.json"
            shutil.move(str(row["path"]), str(destination))
            entry = {"moved_at": time.time(), "name": row["name"],
                     "archived_as": destination.name, "flow_id": row["flow_id"],
                     "status": row["status"], "task_id": row["job_id"],
                     "job_status": row["job_status"], "mtime": row["mtime"]}
            with manifest.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            moved.append(entry)
    return {"workspace": str(root), "cutoff_days": float(older_than_days),
            "apply": bool(apply), "candidates": len(rows),
            "moved": len(moved), "archive_dir": str(target_dir),
            "files": [row["name"] for row in rows]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--older-than-days", type=float, default=30.0)
    parser.add_argument("--archive-dir", default="")
    parser.add_argument("--apply", action="store_true", help="move files (default: dry-run)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = archive_old_flows(args.workspace, older_than_days=args.older_than_days,
                               apply=args.apply,
                               archive_dir=args.archive_dir or None)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        mode = "APPLY" if result["apply"] else "DRY-RUN"
        print(f"[{mode}] candidates={result['candidates']} moved={result['moved']} "
              f"archive={result['archive_dir']}")
        for name in result["files"]:
            print(" -", name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
