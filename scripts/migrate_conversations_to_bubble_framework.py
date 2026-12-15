#!/usr/bin/env python3
"""Optional one-time materialization of BubbleView into conversation files.

Read-time projection (``/api/chat`` -> ``messages[].bubble``) is the primary
mechanism and needs no migration.  This script is for offline snapshots/exports:
it validates every message through the same pure projection, backs up the
conversations directory first, and materializes ``bubble`` +
``bubble_schema_version`` + ``bubble_sha256`` on each message.  It is
idempotent: an up-to-date bubble hash is skipped.

Usage:
  python scripts/migrate_conversations_to_bubble_framework.py --workspace WS --dry-run
  python scripts/migrate_conversations_to_bubble_framework.py --workspace WS --apply
  python scripts/migrate_conversations_to_bubble_framework.py --workspace WS --verify
  python scripts/migrate_conversations_to_bubble_framework.py --workspace WS --rollback WS/conversations.bak-<ts>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from partner.web import bubble_view  # noqa: E402

SCHEMA_VERSION = bubble_view.BUBBLE_SCHEMA_VERSION


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _write_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _conversation_files(workspace: Path) -> list[Path]:
    return sorted((workspace / "conversations").glob("conv_*.json"))


def _load(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _backup_dir(workspace: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = workspace / f"conversations.bak-{stamp}"
    candidate = base
    index = 1
    while candidate.exists():
        candidate = workspace / f"{base.name}-{index}"
        index += 1
    return candidate


def scan(workspace: Path) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "mode": "dry-run", "workspace": str(workspace), "conversations": 0,
        "messages": 0, "already_current": 0, "would_update": 0, "updated": 0,
        "failed": 0, "missing_jobs": 0, "backup": "", "failures": [],
    }
    files = _conversation_files(workspace)
    stats["conversations"] = len(files)
    for path in files:
        conversation = _load(path)
        if conversation is None:
            stats["failed"] += 1
            stats["failures"].append({"file": path.name, "error": "invalid json"})
            continue
        projected = bubble_view.project_conversation(conversation, workspace=workspace)
        for message, view in zip(conversation.get("messages") or [], projected["messages"]):
            stats["messages"] += 1
            if not isinstance(message, dict):
                stats["failed"] += 1
                stats["failures"].append({"file": path.name, "error": "non-object message"})
                continue
            if view["extra"].get("job_missing"):
                stats["missing_jobs"] += 1
            digest = _sha(view)
            cached = message.get("bubble")
            if (message.get("bubble_schema_version") == SCHEMA_VERSION
                    and message.get("bubble_sha256") == digest
                    and isinstance(cached, dict) and _sha(cached) == digest):
                stats["already_current"] += 1
            else:
                stats["would_update"] += 1
    return stats


def apply(workspace: Path, *, dry_run: bool = True) -> dict[str, Any]:
    stats = scan(workspace)
    stats["mode"] = "dry-run" if dry_run else "apply"
    if dry_run or stats["would_update"] == 0:
        return stats
    backup = _backup_dir(workspace)
    shutil.copytree(workspace / "conversations", backup)
    stats["backup"] = str(backup)
    for path in _conversation_files(workspace):
        conversation = _load(path)
        if conversation is None:
            continue
        projected = bubble_view.project_conversation(conversation, workspace=workspace)
        changed = False
        for message, view in zip(conversation.get("messages") or [], projected["messages"]):
            if not isinstance(message, dict):
                continue
            digest = _sha(view)
            cached = message.get("bubble")
            if (message.get("bubble_schema_version") == SCHEMA_VERSION
                    and message.get("bubble_sha256") == digest
                    and isinstance(cached, dict) and _sha(cached) == digest):
                continue
            message["bubble"] = view
            message["bubble_schema_version"] = SCHEMA_VERSION
            message["bubble_sha256"] = digest
            changed = True
        if changed:
            _write_atomic(path, conversation)
            stats["updated"] += 1
    return stats


def verify(workspace: Path) -> dict[str, Any]:
    stats = scan(workspace)
    stats["mode"] = "verify"
    stats["ok"] = stats["failed"] == 0 and stats["would_update"] == 0
    return stats


def rollback(workspace: Path, backup: Path) -> dict[str, Any]:
    backup = Path(backup).expanduser().resolve()
    target = workspace / "conversations"
    if not backup.is_dir():
        raise FileNotFoundError(f"backup directory not found: {backup}")
    files = sorted(backup.glob("conv_*.json"))
    if not files:
        raise ValueError(f"no conv_*.json in backup: {backup}")
    target.mkdir(parents=True, exist_ok=True)
    restored = 0
    for source in files:
        shutil.copy2(source, target / source.name)
        restored += 1
    return {"mode": "rollback", "workspace": str(workspace), "backup": str(backup),
            "restored": restored}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Materialize BubbleView snapshots (optional; read-time projection is primary)")
    parser.add_argument("--workspace", default=os.environ.get("PARTNER_WORKSPACE", "~/partner_workspace"))
    parser.add_argument("--apply", action="store_true", help="backup + materialize (default: dry-run)")
    parser.add_argument("--dry-run", action="store_true", help="scan only (default)")
    parser.add_argument("--verify", action="store_true", help="check materialized hashes match current projection")
    parser.add_argument("--rollback", metavar="BACKUP_DIR", help="restore conversations from a backup")
    parser.add_argument("--json", action="store_true", dest="as_json", help="print JSON stats")
    args = parser.parse_args(argv)
    workspace = Path(args.workspace).expanduser().resolve()
    if args.rollback:
        result = rollback(workspace, Path(args.rollback))
        code = 0
    elif args.verify:
        result = verify(workspace)
        code = 0 if result.get("ok") else 1
    else:
        result = apply(workspace, dry_run=not args.apply)
        code = 0 if result.get("failed", 0) == 0 else 1
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        if result.get("mode") == "rollback":
            print(f"rollback: restored={result['restored']} from {result['backup']}")
        else:
            print(
                f"{result['mode']}: conversations={result['conversations']} messages={result['messages']} "
                f"already_current={result['already_current']} would_update={result['would_update']} "
                f"updated={result['updated']} failed={result['failed']} missing_jobs={result['missing_jobs']}"
                + (f" backup={result['backup']}" if result.get("backup") else "")
                + (f" ok={result.get('ok')}" if "ok" in result else "")
            )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
