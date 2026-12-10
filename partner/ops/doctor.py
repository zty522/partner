"""Bounded local doctor: workspace, token, config, jobs, telemetry, disk."""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path
from typing import Any, Dict, List

from .startup import explain


def _check(name: str, ok: bool, detail: str = "", *, warning: bool = False) -> Dict[str, Any]:
    return {"name": name, "ok": bool(ok), "warning": bool(warning), "detail": detail}


def run_doctor(workspace: str | Path, *, repo_root: str | Path | None = None) -> Dict[str, Any]:
    ws = Path(workspace).expanduser().resolve()
    root = Path(repo_root).expanduser().resolve() if repo_root else ws
    checks: List[Dict[str, Any]] = []
    checks.append(_check("workspace_exists", ws.is_dir(), str(ws)))
    checks.append(_check("workspace_writable", os.access(ws, os.W_OK) if ws.is_dir() else False))
    try:
        usage = shutil.disk_usage(ws if ws.is_dir() else Path.home())
        checks.append(_check("disk_free", usage.free > 1024 ** 3,
                             f"{usage.free / 1024 ** 3:.1f} GiB free", warning=True))
    except OSError as exc:
        checks.append(_check("disk_free", False, str(exc), warning=True))
    token = ws / "state" / "host" / "token"
    if token.is_file():
        mode = stat.S_IMODE(token.stat().st_mode)
        checks.append(_check("host_token_private", mode & 0o077 == 0, f"mode={oct(mode)}",
                             warning=True))
    else:
        checks.append(_check("host_token_private", True, "not configured (optional)", warning=True))
    config = ws / "config" / "partner_config.json"
    if config.is_file():
        try:
            json.loads(config.read_text(encoding="utf-8"))
            checks.append(_check("config_json", True, str(config)))
        except (OSError, ValueError) as exc:
            checks.append(_check("config_json", False, str(exc)))
    jobs_dir = ws / "state" / "application" / "jobs"
    checks.append(_check("jobs_dir", jobs_dir.is_dir() or ws.is_dir(), str(jobs_dir), warning=True))
    telemetry = ws / "state" / "telemetry" / "events.jsonl"
    if telemetry.is_file():
        findings = __import__("partner.ops.telemetry", fromlist=["scan_secrets"]).scan_secrets([telemetry])
        checks.append(_check("telemetry_no_secrets", not findings,
                             json.dumps(findings, ensure_ascii=False)[:600]))
    else:
        checks.append(_check("telemetry_no_secrets", True, "no telemetry yet", warning=True))
    failed = [row for row in checks if not row["ok"] and not row["warning"]]
    warnings = [row for row in checks if not row["ok"] and row["warning"]]
    return {"ok": not failed, "workspace": str(ws), "repo_root": str(root),
            "checks": checks, "failed": len(failed), "warnings": len(warnings),
            "next_action": ("修复失败检查项后重跑 doctor" if failed else
                            "有警告项，建议检查磁盘/token 权限" if warnings else "")}


def main(argv: List[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Partner local doctor")
    parser.add_argument("--workspace", default=os.environ.get("PARTNER_WORKSPACE", ""))
    parser.add_argument("--repo-root", default="")
    args = parser.parse_args(argv)
    if not args.workspace:
        raise SystemExit("--workspace or PARTNER_WORKSPACE is required")
    report = run_doctor(args.workspace, repo_root=args.repo_root or None)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
