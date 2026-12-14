#!/usr/bin/env python3
"""Check that protected files were changed only with a human review marker.

Protected paths are declared in ``scripts/protected_files.json`` (gate code and
schemas, evaluation scripts, CUA audit/approval code, credentials).  A change is
accepted when either:

* a commit in the checked range contains the trailer
  ``Protected-Review: <reviewer> — <reason>``; or
* a review record exists in ``docs-local/protected_reviews/*.json`` with
  ``reviewer``, ``reason``, ``approved_at`` and optional ``files`` globs.

The CLI checks commits in ``BASE..HEAD`` (default ``HEAD~1..HEAD``) so ordinary
working-tree edits do not block local CI before the review marker is added; use
``--working-tree`` for a pre-commit gate or ``--base HEAD`` with approvals.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "scripts" / "protected_files.json"


def load_config(path: Path = DEFAULT_CONFIG) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("categories"), dict):
        raise ValueError("protected config requires categories")
    return value


def protected_entries(config: dict[str, Any]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for category, patterns in (config.get("categories") or {}).items():
        for pattern in patterns or []:
            rows.append((str(category), str(pattern)))
    return rows


def match_protected(path: str, config: dict[str, Any]) -> list[str]:
    """Return matching ``category:pattern`` labels for a repo-relative path."""

    normalized = str(path).replace("\\", "/").lstrip("./")
    labels: list[str] = []
    for category, pattern in protected_entries(config):
        if fnmatch.fnmatch(normalized, pattern):
            labels.append(f"{category}:{pattern}")
    return labels


def protected_paths(paths: Iterable[str], config: dict[str, Any]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for path in paths:
        labels = match_protected(path, config)
        if labels:
            out[str(path)] = labels
    return out


def approval_from_messages(messages: Iterable[str], trailer: str = "Protected-Review") -> list[dict[str, str]]:
    marker = trailer.strip().lower()
    found: list[dict[str, str]] = []
    for message in messages:
        for line in str(message or "").splitlines():
            stripped = line.strip()
            if stripped.lower().startswith(marker + ":"):
                value = stripped.split(":", 1)[1].strip()
                reviewer, _, reason = value.partition("—")
                if not reason:
                    reviewer, _, reason = value.partition("--")
                if reviewer.strip() and reason.strip():
                    found.append({"reviewer": reviewer.strip(), "reason": reason.strip(),
                                  "source": "commit-trailer"})
    return found


def approval_from_records(root: Path, config: dict[str, Any],
                          protected: dict[str, list[str]]) -> list[dict[str, str]]:
    rel = str((config.get("approval") or {}).get("record_dir") or "docs-local/protected_reviews")
    directory = root / rel
    found: list[dict[str, str]] = []
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        reviewer = str(record.get("reviewer") or "").strip()
        reason = str(record.get("reason") or "").strip()
        approved_at = str(record.get("approved_at") or "").strip()
        if not (reviewer and reason and approved_at):
            continue
        files = record.get("files")
        if isinstance(files, list) and files:
            matching = [p for p in protected
                        if any(fnmatch.fnmatch(p, str(pattern)) for pattern in files)]
            if not matching:
                continue
        found.append({"reviewer": reviewer, "reason": reason,
                      "approved_at": approved_at, "source": str(path)})
    return found


def evaluate_changed(changed: Iterable[str], messages: Iterable[str],
                     records: Iterable[dict[str, Any]], config: dict[str, Any]) -> dict[str, Any]:
    changed_list = sorted({str(p).replace("\\", "/") for p in changed if str(p).strip()})
    protected = protected_paths(changed_list, config)
    if not protected:
        return {"ok": True, "protected": {}, "approvals": [], "reason": "no protected files changed"}
    trailer = str((config.get("approval") or {}).get("commit_trailer") or "Protected-Review")
    record_approvals = []
    for record in records:
        if not isinstance(record, dict):
            continue
        files = record.get("files")
        if isinstance(files, list) and files:
            if not any(fnmatch.fnmatch(path, str(pattern))
                       for path in protected for pattern in files):
                continue
        record_approvals.append(dict(record))
    approvals = approval_from_messages(messages, trailer) + record_approvals
    if not approvals:
        return {"ok": False, "protected": protected, "approvals": [],
                "reason": "protected files changed without Protected-Review trailer or review record"}
    return {"ok": True, "protected": protected, "approvals": approvals,
            "reason": f"{len(protected)} protected file(s) approved by {approvals[0].get('reviewer')}"}


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True)


def changed_paths(root: Path, *, base: str, head: str, working_tree: bool) -> list[str]:
    changed: set[str] = set()
    if base:
        try:
            _git(root, "rev-parse", "--verify", base)
            output = _git(root, "diff", "--name-only", f"{base}..{head}")
            changed.update(line.strip() for line in output.splitlines() if line.strip())
        except subprocess.CalledProcessError:
            if base not in {"HEAD~1", "HEAD^"}:
                raise
    if working_tree or not base:
        try:
            output = _git(root, "diff", "--name-only", head)
            changed.update(line.strip() for line in output.splitlines() if line.strip())
            output = _git(root, "ls-files", "--others", "--exclude-standard")
            changed.update(line.strip() for line in output.splitlines() if line.strip())
        except subprocess.CalledProcessError:
            pass
    return sorted(changed)


def commit_messages(root: Path, base: str, head: str) -> list[str]:
    if not base:
        return []
    try:
        output = _git(root, "log", "--format=%B%x00", f"{base}..{head}")
    except subprocess.CalledProcessError:
        return []
    return [chunk.strip() for chunk in output.split("\x00") if chunk.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check protected-file changes for review markers")
    parser.add_argument("--base", default="", help="git base revision (default: HEAD~1)")
    parser.add_argument("--head", default="HEAD", help="git head revision (default: HEAD)")
    parser.add_argument("--working-tree", action="store_true", help="include uncommitted/untracked changes")
    parser.add_argument("--root", default=str(ROOT), help="repository root")
    parser.add_argument("--config", default="", help="protected config path")
    parser.add_argument("--json", action="store_true", help="JSON output")
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    config_path = Path(args.config).expanduser() if args.config else (root / "scripts/protected_files.json")
    config = load_config(config_path)
    base = args.base
    if not base:
        try:
            _git(root, "rev-parse", "--verify", "HEAD~1")
            base = "HEAD~1"
        except subprocess.CalledProcessError:
            base = ""
    changed = changed_paths(root, base=base, head=args.head, working_tree=args.working_tree)
    messages = commit_messages(root, base, args.head) if base else []
    records = approval_from_records(root, config, protected_paths(changed, config))
    result = evaluate_changed(changed, messages, records, config)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result["ok"]:
        print(f"protected files: OK ({result['reason']})")
    else:
        print("protected files: REVIEW REQUIRED", file=sys.stderr)
        for path, labels in result["protected"].items():
            print(f"  {path}: {', '.join(labels)}", file=sys.stderr)
        print("  add commit trailer `Protected-Review: <reviewer> — <reason>` "
              "or a record under docs-local/protected_reviews/", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
