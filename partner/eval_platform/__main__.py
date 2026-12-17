"""CLI for the evaluation base: ``python -m partner.eval_platform ...``.

Exit codes
----------
0   success / gate pass / no regression / replay matched
1   checks failed (run without --gate), gate fail, regression, replay mismatch
2   usage / operational error (unknown suite, missing run, incomparable)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from .models import EXIT_GATE_ERROR, EXIT_GATE_FAIL, EXIT_GATE_PASS
from .registry import SuiteNotFoundError
from .service import EvalPlatform

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_ERROR = 2


def _default_workspace() -> str:
    return os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace"


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False, default=str))


def _common_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--workspace", "-w", default=argparse.SUPPRESS,
                        help="workspace root (default: $PARTNER_WORKSPACE or ~/partner_workspace)")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="machine-readable JSON output")
    return common


def _threshold_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--min-pass-rate", type=float, default=None)
    p.add_argument("--max-failures", type=int, default=None)
    p.add_argument("--max-duration-ms", type=float, default=None)
    p.add_argument("--max-cost-usd", type=float, default=None)
    p.add_argument("--max-regressions", type=int, default=None)
    p.add_argument("--required-check", action="append", default=None, dest="required_checks")
    p.add_argument("--evidence-out", default="", help="copy evidence JSON to this path")


def _thresholds_from(args: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, attr in (
        ("min_pass_rate", "min_pass_rate"), ("max_failures", "max_failures"),
        ("max_duration_ms", "max_duration_ms"), ("max_cost_usd", "max_cost_usd"),
        ("max_regressions", "max_regressions"),
    ):
        value = getattr(args, attr, None)
        if value is not None:
            out[key] = value
    checks = getattr(args, "required_checks", None)
    if checks:
        out["required_checks"] = list(checks)
    return out


def _copy_evidence(evidence: dict[str, Any], out_path: str) -> str:
    if not out_path:
        return ""
    target = Path(out_path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return str(target)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m partner.eval_platform",
        description="Partner evaluation base: versioned suites, deterministic runs, replay, compare, gate.",
    )
    parser.add_argument("--workspace", "-w", default=_default_workspace())
    parser.add_argument("--json", action="store_true", default=False)
    common = _common_parser()
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", parents=[common], help="list suites and versions")
    p_list.add_argument("--suite", default="")

    p_runs = sub.add_parser("runs", parents=[common], help="list persisted runs")
    p_runs.add_argument("--limit", type=int, default=20)
    p_runs.add_argument("--suite", default="")

    p_reg = sub.add_parser("register", parents=[common], help="register a workspace suite JSON")
    p_reg.add_argument("--file", required=True)
    p_reg.add_argument("--overwrite", action="store_true")

    p_run = sub.add_parser("run", parents=[common], help="run a suite version")
    p_run.add_argument("suite_id")
    p_run.add_argument("--version", default="latest")
    p_run.add_argument("--seed", type=int, default=0)
    p_run.add_argument("--gate", action="store_true", help="evaluate CI gate thresholds after the run")
    p_run.add_argument("--base", default="", help="base run id for regression gate")
    p_run.add_argument("--no-report", action="store_true")
    _threshold_options(p_run)

    p_replay = sub.add_parser("replay", parents=[common], help="re-run a persisted run and compare digests")
    p_replay.add_argument("--run", required=True)

    p_cmp = sub.add_parser("compare", parents=[common], help="compare two runs or two suite versions")
    p_cmp.add_argument("--base", default="")
    p_cmp.add_argument("--candidate", default="")
    p_cmp.add_argument("--suite", default="")
    p_cmp.add_argument("--versions", default="", help="A,B: run both versions and compare")
    p_cmp.add_argument("--seed", type=int, default=0)
    p_cmp.add_argument("--gate", action="store_true", help="also gate the candidate against the base run")
    p_cmp.add_argument("--no-report", action="store_true")
    _threshold_options(p_cmp)

    p_rep = sub.add_parser("report", parents=[common], help="generate run report (JSON + markdown)")
    p_rep.add_argument("--run", required=True)
    p_rep.add_argument("--format", choices=("md", "json", "both"), default="both")
    p_rep.add_argument("--out", default="")

    p_gate = sub.add_parser("gate", parents=[common], help="CI gate for a run (optionally with base run)")
    p_gate.add_argument("--run", required=True)
    p_gate.add_argument("--base", default="")
    _threshold_options(p_gate)
    return parser


def _human_run(result: dict[str, Any]) -> str:
    run = result["run"]
    summary = run["summary"]
    lines = [
        f"run {run['run_id']} suite={run['suite_id']}@{run['suite_version']} "
        f"ok={summary['ok']} passed={summary['passed']}/{summary['total']} "
        f"pass_rate={summary['pass_rate']:.3f} duration_ms={run['duration_ms']:.2f} "
        f"cost_usd={run['cost']['cost_usd']}",
        f"  checks_digest={run['checks_digest']}",
    ]
    for check in run.get("checks") or []:
        mark = "PASS" if check.get("ok") else "FAIL"
        lines.append(f"  [{mark}] {check['check_id']} ({check['impl']}, {check['duration_ms']:.2f} ms)")
    if result.get("report"):
        lines.append(f"  report={result['report']['markdown']}")
    if result.get("evidence_paths"):
        lines.append(f"  evidence={result['evidence_paths']['json']}")
    return "\n".join(lines)


def _human_gate(decision: dict[str, Any]) -> str:
    lines = [f"gate run={decision.get('run_id')} verdict={decision.get('verdict')} "
             f"exit_code={decision.get('exit_code')} regressions={decision.get('regressions')}"]
    for req in decision.get("requirements") or []:
        lines.append(f"  [{'ok' if req['ok'] else 'FAIL'}] {req['name']}: actual={req['actual']} "
                     f"expected={req.get('expected')}")
    if decision.get("reasons"):
        lines.append("  reasons: " + "; ".join(decision["reasons"]))
    return "\n".join(lines)


def _human_compare(comparison: dict[str, Any]) -> str:
    lines = [
        f"compare {comparison['base']['run_id']} -> {comparison['candidate']['run_id']} "
        f"comparable={comparison['comparable']} verdict={comparison['verdict']} "
        f"regressions={len(comparison['regressions'])} improvements={len(comparison['improvements'])} "
        f"added={comparison['added_checks']} removed={comparison['removed_checks']}",
        f"  deltas={json.dumps(comparison['deltas'], ensure_ascii=False)}",
    ]
    for row in comparison.get("checks") or []:
        lines.append(f"  {row['check_id']}: {row['status']} (base={row['base_ok']} -> candidate={row['candidate_ok']})")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    workspace = args.workspace
    as_json = bool(args.json)
    platform = EvalPlatform(workspace)
    try:
        cmd = args.command
        if cmd == "list":
            rows = platform.list_suites(suite_id=args.suite)
            if as_json:
                _print_json({"suites": rows, "count": len(rows)})
            else:
                for row in rows:
                    print(f"{row['suite_id']} v{row['suite_version']} [{row['origin']}] "
                          f"checks={row['check_count']} digest={row['digest'][:12]}…")
                if not rows:
                    print("no suites")
            return EXIT_OK
        if cmd == "runs":
            rows = platform.list_runs(limit=args.limit, suite_id=args.suite)
            if as_json:
                _print_json({"runs": rows, "count": len(rows)})
            else:
                for row in rows:
                    print(f"{row.get('run_id')} {row.get('suite_id')}@{row.get('suite_version')} "
                          f"ok={row.get('ok')} passed={row.get('passed')}/{row.get('total')} "
                          f"created={row.get('created_at')}")
                if not rows:
                    print("no runs")
            return EXIT_OK
        if cmd == "register":
            path = Path(args.file).expanduser().resolve()
            suite = json.loads(path.read_text(encoding="utf-8"))
            result = platform.register_suite(suite, overwrite=args.overwrite)
            if as_json:
                _print_json(result)
            else:
                print(f"{'registered' if result.get('registered') else 'unchanged'} "
                      f"{result['suite_id']} v{result['suite_version']} -> {result['path']}")
            return EXIT_OK
        if cmd == "run":
            thresholds = _thresholds_from(args)
            if args.gate:
                result = platform.run_and_gate(
                    args.suite_id, args.version, seed=args.seed,
                    base_run_id=args.base or None, thresholds=thresholds or None,
                    save_evidence=True,
                )
                if args.evidence_out:
                    _copy_evidence(result["evidence"], args.evidence_out)
                if as_json:
                    _print_json(result)
                else:
                    print(_human_run(result))
                    print(_human_gate(result["decision"]))
                return int(result["decision"]["exit_code"])
            result = platform.run(args.suite_id, args.version, seed=args.seed,
                                  save_report=not args.no_report)
            if as_json:
                _print_json(result)
            else:
                print(_human_run(result))
            return EXIT_OK if result["run"]["summary"]["ok"] else EXIT_FAIL
        if cmd == "replay":
            report = platform.replay(args.run)
            if as_json:
                _print_json(report)
            else:
                print(f"replay run={report['run_id']} matched={report['matched']} "
                      f"ok={report['ok']} differences={len(report['differences'])}")
                for diff in report["differences"][:20]:
                    print(f"  {diff}")
            return EXIT_OK if report["matched"] else EXIT_FAIL
        if cmd == "compare":
            thresholds = _thresholds_from(args)
            if args.suite and args.versions:
                parts = [p.strip() for p in args.versions.split(",") if p.strip()]
                if len(parts) != 2:
                    print("error: --versions expects A,B", file=sys.stderr)
                    return EXIT_ERROR
                result = platform.compare_versions(args.suite, parts[0], parts[1], seed=args.seed,
                                                   save_report=not args.no_report)
            elif args.base and args.candidate:
                result = platform.compare_runs(args.base, args.candidate, save_report=not args.no_report)
            else:
                print("error: provide --base/--candidate or --suite/--versions", file=sys.stderr)
                return EXIT_ERROR
            comparison = result["comparison"]
            gated = None
            if args.gate:
                gated = platform.gate(
                    comparison["candidate"]["run_id"],
                    base_run_id=comparison["base"]["run_id"],
                    thresholds=thresholds or None,
                )
                if args.evidence_out:
                    _copy_evidence(gated["evidence"], args.evidence_out)
            if as_json:
                payload = {"comparison": comparison, "report": result.get("report")}
                if gated:
                    payload.update(gated)
                _print_json(payload)
            else:
                print(_human_compare(comparison))
                if result.get("report"):
                    print(f"  report={result['report']['markdown']}")
                if gated:
                    print(_human_gate(gated["decision"]))
            if gated:
                return int(gated["decision"]["exit_code"])
            if not comparison["comparable"]:
                return EXIT_ERROR
            return EXIT_OK if comparison["verdict"] != "regression" else EXIT_FAIL
        if cmd == "report":
            result = platform.report(args.run, fmt=args.format, out=args.out or None)
            if as_json:
                _print_json(result)
            elif args.format == "json":
                print(json.dumps(result.get("json"), ensure_ascii=False, indent=2))
            else:
                print(result.get("markdown", ""))
            return EXIT_OK
        if cmd == "gate":
            result = platform.gate(args.run, base_run_id=args.base or None,
                                   thresholds=_thresholds_from(args) or None)
            if args.evidence_out:
                _copy_evidence(result["evidence"], args.evidence_out)
            if as_json:
                _print_json(result)
            else:
                print(_human_gate(result["decision"]))
                if result.get("evidence_paths"):
                    print(f"  evidence={result['evidence_paths']['json']}")
            return int(result["decision"]["exit_code"])
        parser.print_help()
        return EXIT_ERROR
    except SuiteNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
