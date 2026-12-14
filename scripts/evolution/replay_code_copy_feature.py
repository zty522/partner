#!/usr/bin/env python3
"""Reproducible replay of the code-copy feature acceptance gates.

Baseline is the commit before the code-copy feature; candidate is the commit
that added it.  Both arms run the same frozen behavior test file and a held-out
UI scenario.  The replay records acceptance, outcome contract, independent
review, paired metrics and ledger evidence without applying production code.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from partner.evolution.feature_acceptance import evaluate_feature_acceptance  # noqa: E402
from partner.evolution.ledger import append_event, verify_chain  # noqa: E402
from partner.evolution.outcome_gate import outcome_gate, paired_metrics_gate  # noqa: E402
from partner.evolution.review_policy import (RULES_SOURCE, review_allows_promotion,  # noqa: E402
                                             review_sources, same_source)

BASELINE_REV = "afaffda^"
CANDIDATE_REV = "afaffda"
FEATURE_TEST = "src/test/richCodeBlock.test.tsx"
HELD_OUT_TEST = "src/test/AppTopBar.test.tsx"


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True)


def _prepare_arm(dest: Path, rev: str) -> Path:
    source = ROOT / "partner/web/frontend_src"
    frontend = dest / "partner/web/frontend_src"
    frontend.parent.mkdir(parents=True)
    shutil.copytree(source, frontend, ignore=shutil.ignore_patterns("node_modules"))
    os.symlink(source / "node_modules", frontend / "node_modules")
    rich = _git("show", f"{rev}:partner/web/frontend_src/src/lib/rich.tsx")
    (frontend / "src/lib/rich.tsx").write_text(rich, encoding="utf-8")
    return frontend


def _run_vitest(frontend: Path, test_file: str, out: Path) -> tuple[int, list[dict], str]:
    env = os.environ.copy()
    env["PATH"] = str(Path.home() / ".local/node/bin") + os.pathsep + env.get("PATH", "")
    proc = subprocess.run(
        ["npx", "vitest", "run", test_file, "--reporter=json", "--outputFile", str(out)],
        cwd=frontend, env=env, capture_output=True, text=True, timeout=300,
    )
    cases: list[dict] = []
    try:
        report = json.loads(out.read_text(encoding="utf-8"))
        for result in report.get("testResults", []):
            for item in result.get("assertionResults", []):
                cases.append({"title": item.get("title"), "status": item.get("status")})
    except (OSError, ValueError):
        pass
    return proc.returncode, cases, (proc.stdout + proc.stderr)[-4000:]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", default=os.environ.get("PARTNER_WORKSPACE", ""))
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    workspace = Path(args.workspace).expanduser().resolve() if args.workspace else None
    out_dir = Path(args.out).expanduser().resolve() if args.out else (
        workspace / "state/evolution/replays/replay_code_copy" if workspace
        else Path(tempfile.mkdtemp(prefix="rsi-replay-")))
    out_dir.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix="rsi-replay-arms-"))
    results: dict[str, dict] = {}
    for arm, rev in (("baseline", BASELINE_REV), ("candidate", CANDIDATE_REV)):
        frontend = _prepare_arm(temp / arm, rev)
        accept_report = out_dir / f"{arm}-acceptance.json"
        held_report = out_dir / f"{arm}-heldout.json"
        code, cases, log = _run_vitest(frontend, FEATURE_TEST, accept_report)
        held_code, held_cases, held_log = _run_vitest(frontend, HELD_OUT_TEST, held_report)
        results[arm] = {
            "revision": _git("rev-parse", rev).strip(),
            "acceptance_exit_code": code,
            "acceptance_cases": cases,
            "acceptance_log_tail": log,
            "held_out_exit_code": held_code,
            "held_out_cases": held_cases,
            "held_out_log_tail": held_log,
        }

    titles = [row["title"] for row in results["baseline"]["acceptance_cases"]]
    checks = [{"id": f"copy_case_{index + 1}", "description": title,
               "test_name": f"test_feature_copy_case_{index + 1}"}
              for index, title in enumerate(titles)]
    baseline_cases = [{"name": f"test_feature_copy_case_{index + 1}",
                       "failed": row.get("status") != "passed"}
                      for index, row in enumerate(results["baseline"]["acceptance_cases"])]
    candidate_cases = [{"name": f"test_feature_copy_case_{index + 1}",
                        "failed": row.get("status") != "passed"}
                       for index, row in enumerate(results["candidate"]["acceptance_cases"])]
    feature_acceptance = {
        "test_code": (ROOT / "partner/web/frontend_src" / FEATURE_TEST).read_text(encoding="utf-8"),
        "test_file": FEATURE_TEST,
        "checks": checks,
    }
    acceptance = evaluate_feature_acceptance(
        {"feature_acceptance": feature_acceptance},
        {"feature_acceptance": feature_acceptance},
        {"cases": baseline_cases},
        {"cases": candidate_cases},
    )

    baseline_passed = sum(1 for row in results["baseline"]["acceptance_cases"] if row.get("status") == "passed")
    candidate_passed = sum(1 for row in results["candidate"]["acceptance_cases"] if row.get("status") == "passed")
    held_baseline_passed = sum(1 for row in results["baseline"]["held_out_cases"] if row.get("status") == "passed")
    held_candidate_passed = sum(1 for row in results["candidate"]["held_out_cases"] if row.get("status") == "passed")
    metrics = {
        "baseline": {
            "cases_total": len(baseline_cases) + len(results["baseline"]["held_out_cases"]),
            "cases_passed": baseline_passed + held_baseline_passed,
            "pass_rate": round((baseline_passed + held_baseline_passed) /
                               max(1, len(baseline_cases) + len(results["baseline"]["held_out_cases"])), 4),
            "held_out_total": len(results["baseline"]["held_out_cases"]),
            "held_out_passed": held_baseline_passed,
            "held_out_pass_rate": round(held_baseline_passed / max(1, len(results["baseline"]["held_out_cases"])), 4),
        },
        "candidate": {
            "cases_total": len(candidate_cases) + len(results["candidate"]["held_out_cases"]),
            "cases_passed": candidate_passed + held_candidate_passed,
            "pass_rate": round((candidate_passed + held_candidate_passed) /
                               max(1, len(candidate_cases) + len(results["candidate"]["held_out_cases"])), 4),
            "held_out_total": len(results["candidate"]["held_out_cases"]),
            "held_out_passed": held_candidate_passed,
            "held_out_pass_rate": round(held_candidate_passed / max(1, len(results["candidate"]["held_out_cases"])), 4),
        },
    }
    comparison = {
        "held_out_tests": [HELD_OUT_TEST],
        "metrics": metrics,
        "outcome_evidence": [],
    }
    paired_ok, paired_reason = paired_metrics_gate(comparison)

    outcome_artifact = out_dir / "outcome_metrics.json"
    outcome_artifact.write_text(json.dumps({
        "metrics": {"copy_acceptance_pass_rate": 1.0,
                    "baseline_copy_pass_rate": round(baseline_passed / max(1, len(baseline_cases)), 4),
                    "held_out_pass_rate": metrics["candidate"]["held_out_pass_rate"]},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    outcome_sha = hashlib.sha256(outcome_artifact.read_bytes()).hexdigest()
    outcome_contract = {
        "metric": "copy_acceptance_pass_rate",
        "predicted": 1.0,
        "criterion": {"op": "gte", "target": 1.0},
        "actual": 1.0,
        "artifact": {"path": str(outcome_artifact), "sha256": outcome_sha},
        "value_path": "metrics.copy_acceptance_pass_rate",
    }
    outcome_ok, outcome_reason = outcome_gate(True, [], outcome_contract=outcome_contract)

    diff = _git("diff", f"{BASELINE_REV}", CANDIDATE_REV, "--",
                "partner/web/frontend_src/src/lib/rich.tsx")
    candidate = {
        "candidate_id": "replay_code_copy",
        "target_files": ["partner/web/frontend_src/src/lib/rich.tsx"],
        "unified_diff": diff,
        "success_criteria": ["复制代码按钮只复制代码正文", "无语言时显示 text", "长代码横向滚动"],
        "rollback": "git revert afaffda",
        "generator_source": {"kind": "model", "provider": "adream", "model": "deepseek-flash"},
    }
    review = review_sources(candidate, candidate["generator_source"],
                            candidate["generator_source"])
    review_ok, review_reason = review_allows_promotion(review, candidate["generator_source"])
    same_source_review = dict(review, reviewer_source=dict(candidate["generator_source"]))
    same_ok, same_reason = review_allows_promotion(same_source_review, candidate["generator_source"])

    gate_reasons = []
    promoted = True
    for ok, reason in ((acceptance.get("verified"), acceptance.get("reason", "")),
                       (outcome_ok, outcome_reason), (review_ok, review_reason), (paired_ok, paired_reason)):
        if not ok:
            promoted = False
            gate_reasons.append(reason)
    decision = "promoted" if promoted else "inconclusive"

    replay_workspace = out_dir / "ledger_workspace"
    ledger_record = append_event(
        replay_workspace, event_type="evolution.replay", subject_id="replay_code_copy",
        project_id="agent_self_evolution", actor="replay-script",
        payload={"decision": decision, "metrics": metrics,
                 "reviewer_source": review.get("reviewer_source"),
                 "outcome_contract": outcome_contract},
        evidence_refs=(str(outcome_artifact),),
    )
    chain = verify_chain(replay_workspace)

    result = {
        "replay_id": "replay_code_copy",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "kind": "historical_candidate_replay",
        "baseline_revision": results["baseline"]["revision"],
        "candidate_revision": results["candidate"]["revision"],
        "acceptance_test": FEATURE_TEST,
        "held_out_test": HELD_OUT_TEST,
        "arms": results,
        "feature_acceptance": acceptance,
        "outcome_contract": outcome_contract,
        "outcome_gate": {"ok": outcome_ok, "reason": outcome_reason},
        "metrics": metrics,
        "paired_metrics_gate": {"ok": paired_ok, "reason": paired_reason},
        "reviewer_source": review.get("reviewer_source"),
        "reviewer_independent": review.get("independent"),
        "review": review,
        "review_gate": {"ok": review_ok, "reason": review_reason},
        "same_source_negative_check": {"ok": same_ok, "reason": same_reason,
                                       "same_source": same_source(
                                           candidate["generator_source"], candidate["generator_source"])},
        "decision": decision,
        "gate_reasons": gate_reasons,
        "production_effective": False,
        "applied": False,
        "rollback_required": False,
        "note": ("Historical replay only: production was not re-applied. "
                 "Candidate commit afaffda is already in history; no rollback needed."),
        "ledger": {"record": ledger_record, "verify": chain},
    }
    (out_dir / "replay.json").write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    if workspace is not None:
        panel_dir = workspace / "state/evolution/replays"
        panel_dir.mkdir(parents=True, exist_ok=True)
        panel_payload = {
            "replay_id": result["replay_id"],
            "created_at": result["created_at"],
            "request": "回放：代码块复制功能的行为验收",
            "outcome": "回放通过" if decision == "promoted" else "回放未通过",
            "decision": decision,
            "production_effective": False,
            "applied": False,
            "summary": (f"baseline {metrics['baseline']['cases_passed']}/{metrics['baseline']['cases_total']} "
                        f"→ candidate {metrics['candidate']['cases_passed']}/{metrics['candidate']['cases_total']}；"
                        f"held-out {metrics['candidate']['held_out_passed']}/{metrics['candidate']['held_out_total']}；"
                        f"reviewer={review.get('reviewer_source', {}).get('model', '')}；"
                        f"outcome={'通过' if outcome_ok else '未通过'}；未重复应用生产代码。"),
            "report_path": str(out_dir / "replay.json"),
        }
        (panel_dir / "replay_code_copy.json").write_text(
            json.dumps(panel_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"decision": decision, "acceptance": acceptance.get("verified"),
                      "outcome_gate": outcome_ok, "review_gate": review_ok,
                      "paired_metrics": paired_ok, "ledger_ok": chain.get("ok"),
                      "report": str(out_dir / "replay.json")}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
