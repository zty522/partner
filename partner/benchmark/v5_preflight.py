"""v5 study preflight gate — make "cannot run" an explicit state.

Audit finding (2026-11-05): ``v5_real_four_project_pilot.json`` froze four real
project tasks with full hypotheses H1-H4, eight ablation arms, retention
checkpoints and a blinded two-human protocol — but three of four
``artifact_path`` values point at ``/mnt/e/work/projects/...``, a path that
exists neither on the server nor on the analyst's Windows machine, and
``$WS/state/benchmarks`` was never created.  The study was designed and never
executed, and the old test asserted ``Path(artifact_path).is_file()`` for all
four, so it could only fail — with no way to say *which* task was unrunnable
or why.

This gate answers that precisely: per task, executable or blocked-with-reason, a
digest per readable artifact, and the coverage ratio.  Nothing is invented: a
missing artifact is reported, never substituted by a rebuilt number.
"""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping

from partner.benchmark.v5_protocol import load_and_validate, resolve_metric

BLOCK_REASONS = (
    "artifact_missing",
    "learning_card_missing",
    "metric_unresolvable",
    "direction_contradicted",
)


def _digest(path: Path) -> str:
    try:
        return "sha256:" + sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _task_verdict(task: Mapping[str, Any]) -> dict[str, Any]:
    task_id = str(task.get("task_id") or "")
    artifact = str(task.get("artifact_path") or "")
    source = str(task.get("source_path") or "")
    direction = str(task.get("direction") or "")
    row: dict[str, Any] = {
        "task_id": task_id,
        "domain": str(task.get("domain") or ""),
        "artifact_path": artifact,
        "direction": direction,
        "baseline_candidate": str(task.get("baseline_candidate") or ""),
        "learned_candidate": str(task.get("learned_candidate") or ""),
    }
    if not source or not Path(source).is_file():
        row.update(status="blocked", reason="learning_card_missing",
                   detail=f"learning card not readable: {source}")
        return row
    path = Path(artifact) if artifact else None
    if path is None or not path.is_file():
        row.update(status="blocked", reason="artifact_missing",
                   detail=("artifact path does not exist on this host: %s "
                           "(original data may live on the author's machine)"
                           % artifact))
        return row
    try:
        baseline = resolve_metric(path, task["candidates"][task["baseline_candidate"]])
        learned = resolve_metric(path, task["candidates"][task["learned_candidate"]])
    except Exception as exc:  # noqa: BLE001 - any parse/pointer failure is a block
        row.update(status="blocked", reason="metric_unresolvable",
                   detail=f"{type(exc).__name__}: {exc}"[:240])
        return row
    better = learned > baseline if direction == "higher_is_better" else learned < baseline
    if not better:
        row.update(status="blocked", reason="direction_contradicted",
                   baseline_value=baseline, learned_value=learned,
                   detail=("the frozen learning card claims '%s' is preferable to '%s' "
                           "but the artifact says otherwise; the card/artifact pair "
                           "cannot be used as evidence"
                           % (task.get("learned_candidate"), task.get("baseline_candidate"))))
        return row
    row.update(status="executable", baseline_value=baseline, learned_value=learned,
               effect=round(learned - baseline, 6),
               artifact_sha256=_digest(path),
               learning_card_sha256=_digest(Path(source)))
    return row


def preflight(study_path: str | Path) -> dict[str, Any]:
    """Validate the study contract, then classify every task as runnable or not."""
    value = load_and_validate(study_path)
    rows = [_task_verdict(task) for task in value.get("tasks") or []]
    executable = [r for r in rows if r["status"] == "executable"]
    blocked = [r for r in rows if r["status"] != "executable"]
    return {
        "study_name": str(value.get("study_name") or ""),
        "benchmark_version": str(value.get("benchmark_version") or ""),
        "study_digest": _digest(Path(study_path)),
        "study_path": str(study_path),
        "tasks": rows,
        "executable": executable,
        "blocked": blocked,
        "coverage": {
            "executable": len(executable),
            "total": len(rows),
            "ratio": round(len(executable) / len(rows), 4) if rows else 0.0,
            "hypothesis_scope": (
                "H1 requires >=3 of 4 holdout projects; with coverage %d/%d the "
                "full H1 cannot be adjudicated — only the executable subset can"
                % (len(executable), len(rows))),
        },
    }


def write_report(workspace: str, study_path: str | Path, *, stamp: str = "") -> Path:
    result = preflight(study_path)
    import time
    stamp = stamp or time.strftime("%Y%m%d")
    out = Path(workspace) / "state" / "benchmarks" / f"v5_preflight_{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(result)
    payload["checked_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def _cli() -> int:
    import argparse
    import os
    parser = argparse.ArgumentParser(description="v5 study preflight gate")
    parser.add_argument("--study", required=True)
    parser.add_argument("--workspace", default=os.environ.get("PARTNER_WORKSPACE", ""))
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    result = preflight(args.study)
    if args.write and args.workspace:
        path = write_report(args.workspace, args.study)
        result["report_path"] = str(path)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["coverage"]["executable"] > 0 else 2


if __name__ == "__main__":
    raise SystemExit(_cli())
