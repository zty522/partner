"""Bridge: agent_benchmark reports -> RSI scorecard / gate (stdlib only).

``~/agent_benchmark`` (outside this repo) compares partner with other agent
systems on workspace tasks.  This module ingests its JSON reports so the same
scorecard and gate vocabulary used by ``benchmark/rsi`` can consume them.

Usage:
    python benchmark/rsi/agent_benchmark.py --root ~/agent_benchmark --out ...
    python benchmark/rsi/agent_benchmark.py --root ... --name partner --min-pass-rate 0.8
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

DEFAULT_ROOT = Path(os.environ.get("PARTNER_AGENT_BENCHMARK_DIR") or (Path.home() / "agent_benchmark"))


def discover_reports(root: str | Path) -> List[Dict[str, Any]]:
    base = Path(root).expanduser()
    reports: List[Dict[str, Any]] = []
    for path in sorted(base.glob("results/result-*/*/report.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get("name"):
            continue
        reports.append({"path": str(path), **data})
    return reports


def normalize_report(report: Dict[str, Any]) -> Dict[str, Any]:
    tasks: List[Dict[str, Any]] = []
    for row in report.get("tasks") or []:
        if not isinstance(row, dict) or row.get("status") != "implemented":
            continue
        wrapper = row.get("wrapper_run") if isinstance(row.get("wrapper_run"), dict) else {}
        tasks.append({
            "task_id": str(row.get("id") or ""),
            "ok": row.get("result") == "passed",
            "result": str(row.get("result") or ""),
            "seconds": wrapper.get("seconds"),
            "failure_class": row.get("failure_class"),
        })
    return {
        "system": str(report.get("name") or ""),
        "run_id": str(report.get("run_id") or ""),
        "suite": str(report.get("suite") or ""),
        "suite_version": str(report.get("version") or ""),
        "partner_version": str(report.get("partner_version") or ""),
        "started_at": str(report.get("started_at") or ""),
        "tasks": tasks,
        "source": str(report.get("path") or ""),
    }


def latest_per_system(reports: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    latest: Dict[str, Dict[str, Any]] = {}
    for report in reports:
        normalized = normalize_report(report)
        key = normalized["system"]
        if not key:
            continue
        current = latest.get(key)
        if current is None or (normalized["run_id"] or "") >= (current["run_id"] or ""):
            latest[key] = normalized
    return latest


def scorecard(report: Dict[str, Any]) -> Dict[str, Any]:
    tasks = list(report.get("tasks") or [])
    total = len(tasks)
    passed = sum(1 for task in tasks if task.get("ok"))
    seconds = sum(float(task.get("seconds") or 0.0) for task in tasks)
    return {
        "system": report.get("system"),
        "run_id": report.get("run_id"),
        "suite": report.get("suite"),
        "suite_version": report.get("suite_version"),
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": round(passed / total, 6) if total else 0.0,
        "seconds": round(seconds, 2),
        "regressions": [task["task_id"] for task in tasks if not task.get("ok")],
    }


def gate(report: Dict[str, Any], *, min_pass_rate: float = 1.0) -> Dict[str, Any]:
    card = scorecard(report)
    reasons: List[str] = []
    if not card["total"]:
        reasons.append("no implemented tasks in report")
    if card["pass_rate"] + 1e-9 < float(min_pass_rate):
        reasons.append(f"pass_rate {card['pass_rate']:.3f} < {min_pass_rate:.3f}")
    return {"ok": not reasons, "reasons": reasons, "scorecard": card}


def build_summary(reports: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    latest = latest_per_system(reports)
    cards = {name: scorecard(report) for name, report in sorted(latest.items())}
    return {
        "schema_version": 1,
        "systems": sorted(latest),
        "scorecards": cards,
        "latest_runs": {name: report.get("run_id") for name, report in latest.items()},
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--out", default="")
    parser.add_argument("--name", default="partner")
    parser.add_argument("--min-pass-rate", type=float, default=1.0)
    parser.add_argument("--check", action="store_true", help="exit 1 when the gate fails")
    args = parser.parse_args(argv)
    reports = discover_reports(args.root)
    if not reports:
        print(f"no agent_benchmark reports under {args.root}", file=sys.stderr)
        return 2
    summary = build_summary(reports)
    latest = latest_per_system(reports)
    if args.name:
        if args.name not in latest:
            summary["gate"] = {"ok": False, "reasons": [f"system {args.name!r} not found"]}
        else:
            summary["gate"] = gate(latest[args.name], min_pass_rate=args.min_pass_rate)
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out}")
    else:
        print(text)
    if args.check and not (summary.get("gate") or {}).get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
