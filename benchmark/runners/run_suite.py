#!/usr/bin/env python3
"""Run a benchmark suite, aggregate a scorecard and write report.json/html."""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from benchmark.rsi import gates, scorecard  # noqa: E402
from partner.agent.spec_validate import validate  # noqa: E402

REPORT_SCHEMA = ROOT / "benchmark/support/schemas/report.schema.json"


def discover_tasks(*, fast: bool) -> List[Path]:
    tasks: List[Path] = []
    for spec in sorted((ROOT / "benchmark" / "tasks").glob("*/**/task.json")):
        try:
            data = json.loads(spec.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if fast and not data.get("fast"):
            continue
        tasks.append(spec.parent)
    return tasks


def _run_one(task_dir: Path, out_dir: Path) -> Dict[str, Any]:
    command = [sys.executable, str(ROOT / "benchmark/runners/run_task.py"),
               "--task", str(task_dir), "--out", str(out_dir)]
    proc = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=180)
    task_id = task_dir.relative_to(ROOT / "benchmark/tasks").as_posix()
    receipt_path = out_dir / (task_id.replace("/", "__") + ".json")
    if receipt_path.is_file():
        return json.loads(receipt_path.read_text(encoding="utf-8"))
    return {"task_id": task_id, "ok": False, "score": 0.0,
            "details": {"error": (proc.stderr or proc.stdout or "")[-500:]},
            "seconds": 0.0}


def _render_html(report: Dict[str, Any]) -> str:
    rows = "".join(
        f"<tr><td>{html.escape(str(row.get('task_id')))}</td>"
        f"<td>{'PASS' if row.get('ok') else 'FAIL'}</td>"
        f"<td>{row.get('score')}</td><td>{row.get('seconds')}s</td>"
        f"<td><pre>{html.escape(json.dumps(row.get('details') or {}, ensure_ascii=False))[:400]}</pre></td></tr>"
        for row in report["tasks"])
    summary = json.dumps(report["summary"], ensure_ascii=False)
    return f"""<!doctype html><meta charset="utf-8"><title>partner benchmark</title>
<h1>partner benchmark report</h1>
<p>suite={html.escape(str(report['suite']))} fast={report['fast']} generated={html.escape(report['generated_at'])}</p>
<pre>{html.escape(summary)}</pre>
<table border="1" cellpadding="4"><tr><th>task</th><th>ok</th><th>score</th><th>time</th><th>details</th></tr>{rows}</table>
"""


def run_suite(*, fast: bool, out_dir: Path) -> Dict[str, Any]:
    tasks = discover_tasks(fast=fast)
    started = time.time()
    receipts: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="bench-receipts-") as tmp:
        for task_dir in tasks:
            receipts.append(_run_one(task_dir, Path(tmp)))
    summary = scorecard.summarize(receipts, seconds=time.time() - started)
    report = {
        "schema_version": 1,
        "suite": "fast" if fast else "full",
        "fast": fast,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "tasks": receipts,
        "summary": summary,
    }
    errors = validate(report, json.loads(REPORT_SCHEMA.read_text(encoding="utf-8")))
    if errors:
        raise ValueError(f"invalid report: {errors}")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    (out_dir / "report.html").write_text(_render_html(report), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fast", action="store_true", help="run the deterministic fast subset")
    parser.add_argument("--all", action="store_true", help="run every task")
    parser.add_argument("--out", default=str(ROOT / "benchmark/.report"))
    args = parser.parse_args()
    fast = bool(args.fast) and not args.all
    report = run_suite(fast=fast, out_dir=Path(args.out))
    summary = report["summary"]
    print(f"benchmark suite={report['suite']} tasks={summary['total']} "
          f"passed={summary['passed']} failed={summary['failed']} "
          f"pass_rate={summary['pass_rate']:.3f} seconds={summary['seconds']:.2f}")
    passed, reason = gates.fast_suite_passed(report)
    if not passed:
        print(f"benchmark gate failed: {reason}", file=sys.stderr)
        return 1
    print(f"benchmark report: {Path(args.out) / 'report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
