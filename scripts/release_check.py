#!/usr/bin/env python3
"""Release gate (G16): version/changelog/tag/docs/benchmark/public-hygiene checks.

Usage:
  python scripts/release_check.py --check
  python scripts/release_check.py --check --skip-benchmark
  python scripts/release_check.py --check --require-tag v1.3.0

Writes a bounded JSON report under docs-local/release/ci_report.json (local-only;
the GitHub workflow uploads benchmark/.report/report.json as the CI artifact).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
REPORT = ROOT / "docs-local" / "release" / "ci_report.json"


def _run(command: List[str], timeout: int = 300) -> Dict[str, Any]:
    try:
        proc = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True,
                              timeout=timeout)
        return {"ok": proc.returncode == 0, "returncode": proc.returncode,
                "output": ((proc.stdout or "") + (proc.stderr or ""))[-3000:]}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "returncode": -1, "output": f"{type(exc).__name__}: {exc}"}


def _version() -> str:
    import re

    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r"(?m)^version\s*=\s*\"([^\"]+)\"", text)
    if not match:
        raise RuntimeError("pyproject.toml has no project version")
    return match.group(1)


def check(*, skip_benchmark: bool = False, require_tag: str = "") -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    version = _version()
    import partner

    package_version = str(partner.__version__)
    checks.append({"name": "version_consistency", "ok": version == package_version,
                   "detail": f"pyproject={version} package={package_version}"})
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8") if (ROOT / "CHANGELOG.md").is_file() else ""
    checks.append({"name": "changelog_entry", "ok": f"## [{version}]" in changelog,
                   "detail": f"CHANGELOG.md contains ## [{version}]"})
    workflow = (ROOT / ".github/workflows/ci.yml")
    workflow_text = workflow.read_text(encoding="utf-8") if workflow.is_file() else ""
    checks.append({"name": "ci_workflow", "ok": bool(workflow_text)
                   and "scripts/ci.sh" in workflow_text
                   and "upload-artifact" in workflow_text,
                   "detail": ".github/workflows/ci.yml runs CI and uploads an artifact"})
    catalog_check = _run([sys.executable, "tools/build_docs_catalog.py", "--check"], timeout=60)
    checks.append({"name": "docs_catalog", "ok": catalog_check["ok"],
                   "detail": catalog_check["output"][-500:]})
    docs_check = _run([sys.executable, "scripts/check_docs.py"], timeout=180)
    checks.append({"name": "docs_check", "ok": docs_check["ok"],
                   "detail": docs_check["output"][-500:]})
    tracked = _run(["git", "ls-files", "docs-local", "benchmark/local"], timeout=30)
    tracked_files = [line for line in tracked.get("output", "").splitlines() if line.strip()]
    checks.append({"name": "public_hygiene", "ok": not tracked_files,
                   "detail": f"tracked private files: {len(tracked_files)}"})
    prepush = _run(["bash", "scripts/security/prepush_check.sh"], timeout=180)
    checks.append({"name": "prepush_check", "ok": prepush["ok"],
                   "detail": prepush["output"][-800:]})
    if skip_benchmark:
        checks.append({"name": "benchmark_fast", "ok": True,
                       "detail": "skipped by --skip-benchmark"})
    else:
        benchmark = _run([sys.executable, "benchmark/runners/run_suite.py", "--fast",
                          "--out", "benchmark/.report"], timeout=300)
        checks.append({"name": "benchmark_fast", "ok": benchmark["ok"],
                       "detail": benchmark["output"][-800:]})
    if require_tag:
        tag = _run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{require_tag}"], timeout=30)
        checks.append({"name": "tag_exists", "ok": tag["ok"], "detail": require_tag})
    report = {"schema_version": 1, "version": version, "ok": all(row["ok"] for row in checks),
              "checks": checks}
    return report


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--skip-benchmark", action="store_true")
    parser.add_argument("--require-tag", default="")
    args = parser.parse_args(argv)
    report = check(skip_benchmark=args.skip_benchmark, require_tag=args.require_tag)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
