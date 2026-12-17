"""JSON + Markdown report generation for runs, comparisons and gates."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Mapping

from .models import REPORT_FORMAT, now_iso

REPORTS_SUBDIR = Path("state/eval_platform/reports")
EVIDENCE_SUBDIR = Path("state/eval_platform/evidence")
_SAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def safe_name(value: Any, fallback: str = "x") -> str:
    cleaned = _SAFE_RE.sub("_", str(value or "")).strip("._")
    return cleaned[:80] or fallback


def reports_dir(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / REPORTS_SUBDIR


def evidence_dir(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / EVIDENCE_SUBDIR


def _fmt_ms(value: Any) -> str:
    try:
        return f"{float(value):.2f} ms"
    except (TypeError, ValueError):
        return "-"


def render_run_markdown(run: Mapping[str, Any]) -> str:
    summary = run.get("summary") if isinstance(run.get("summary"), Mapping) else {}
    cost = run.get("cost") if isinstance(run.get("cost"), Mapping) else {}
    checks = run.get("checks") or []
    lines = [
        f"# Eval run `{run.get('run_id')}` — {run.get('suite_id')}@{run.get('suite_version')}",
        "",
        f"- Verdict: **{'PASS' if summary.get('ok') else 'FAIL'}** "
        f"({summary.get('passed', 0)}/{summary.get('total', 0)} checks, "
        f"pass_rate={summary.get('pass_rate', 0):.3f})",
        f"- Created: `{run.get('created_at')}` · finished: `{run.get('finished_at')}`",
        f"- Duration: `{_fmt_ms(run.get('duration_ms'))}` · seed: `{run.get('seed')}`",
        f"- Suite digest: `{run.get('suite_digest')}`",
        f"- Checks digest: `{run.get('checks_digest')}`",
        f"- Result sha256: `{run.get('result_sha256', '')}`",
        f"- Cost: model_calls=`{cost.get('model_calls', 0)}` tokens_in=`{cost.get('tokens_in', 0)}` "
        f"tokens_out=`{cost.get('tokens_out', 0)}` cost_usd=`{cost.get('cost_usd', 0.0)}` "
        f"source=`{cost.get('source', '')}` (estimated)",
        "",
        "## Checks",
        "",
        "| Check | Impl | Kind | OK | Severity | Duration | Detail digest |",
        "|---|---|---|---|---|---|---|",
    ]
    for check in checks:
        mark = "pass" if check.get("ok") else "**FAIL**"
        lines.append(
            f"| `{check.get('check_id')}` | `{check.get('impl')}` | {check.get('kind')} | {mark} | "
            f"{check.get('severity')} | {_fmt_ms(check.get('duration_ms'))} | "
            f"`{str(check.get('detail_digest') or '')[:16]}…` |"
        )
    failed = [c for c in checks if not c.get("ok")]
    if failed:
        lines += ["", "## Failures", "", "```json",
                  json.dumps([{k: c.get(k) for k in ("check_id", "impl", "error", "detail")}
                              for c in failed], ensure_ascii=False, indent=2)[:4000], "```"]
    supplemental = run.get("supplemental") if isinstance(run.get("supplemental"), Mapping) else {}
    lines += ["", "## Supplemental judge (never affects pass/fail)", "",
              f"- enabled=`{supplemental.get('enabled')}` available=`{supplemental.get('available')}` "
              f"used=`{supplemental.get('used')}` reason=`{supplemental.get('reason', '')}`"]
    trace = run.get("trace") or []
    lines += ["", "## Trace", "",
              f"{len(trace)} trace step(s); persisted in `trace.jsonl` next to `result.json`."]
    lines += ["", "## Reproduce", "", "```bash",
              f"python -m partner.eval_platform replay --run {run.get('run_id')}",
              f"python -m partner.eval_platform report --run {run.get('run_id')}",
              "```", ""]
    return "\n".join(lines)


def render_compare_markdown(comparison: Mapping[str, Any]) -> str:
    base = comparison.get("base") or {}
    cand = comparison.get("candidate") or {}
    deltas = comparison.get("deltas") or {}
    lines = [
        f"# Eval comparison — `{base.get('run_id')}` → `{cand.get('run_id')}`",
        "",
        f"- Comparable: `{comparison.get('comparable')}` · verdict: **{comparison.get('verdict')}**",
        f"- Base: `{base.get('suite_id')}@{base.get('suite_version')}` · "
        f"pass_rate `{base.get('summary', {}).get('pass_rate')}`",
        f"- Candidate: `{cand.get('suite_id')}@{cand.get('suite_version')}` · "
        f"pass_rate `{cand.get('summary', {}).get('pass_rate')}`",
        f"- Regressions: `{len(comparison.get('regressions') or [])}` · "
        f"improvements: `{len(comparison.get('improvements') or [])}` · "
        f"added checks: `{len(comparison.get('added_checks') or [])}` · "
        f"removed checks: `{len(comparison.get('removed_checks') or [])}`",
        f"- Deltas: pass_rate=`{deltas.get('pass_rate')}` passed=`{deltas.get('passed')}` "
        f"failed=`{deltas.get('failed')}` total=`{deltas.get('total')}` "
        f"duration_ms=`{deltas.get('duration_ms')}` cost_usd=`{deltas.get('cost_usd')}`",
        "",
        "## Checks",
        "",
        "| Check | Status | Base | Candidate | Detail changed |",
        "|---|---|---|---|---|",
    ]
    for row in comparison.get("checks") or []:
        lines.append(
            f"| `{row.get('check_id')}` | {row.get('status')} | {row.get('base_ok')} | "
            f"{row.get('candidate_ok')} | {row.get('detail_changed', '')} |"
        )
    regressions = comparison.get("regressions") or []
    if regressions:
        lines += ["", "## Regressions", ""]
        for item in regressions:
            lines.append(f"- `{item.get('check_id')}`: {item.get('kind')} "
                         f"(base={item.get('base_ok')} → candidate={item.get('candidate_ok')})")
    suite_diff = comparison.get("suite_diff")
    if isinstance(suite_diff, Mapping):
        lines += ["", "## Suite version diff", "",
                  f"- `{suite_diff.get('suite_id')}` "
                  f"v{suite_diff.get('from_version')} → v{suite_diff.get('to_version')}",
                  f"- checks added: `{suite_diff.get('checks_added')}`",
                  f"- checks removed: `{suite_diff.get('checks_removed')}`",
                  f"- checks changed: `{suite_diff.get('checks_changed')}`"]
    lines.append("")
    return "\n".join(lines)


def render_gate_markdown(decision: Mapping[str, Any], evidence: Mapping[str, Any] | None = None) -> str:
    lines = [
        f"# Eval gate — `{decision.get('run_id')}`",
        "",
        f"- Verdict: **{str(decision.get('verdict', '')).upper()}** "
        f"(exit code `{decision.get('exit_code')}`)",
        f"- Suite: `{decision.get('suite_id')}@{decision.get('suite_version')}`",
        f"- Base run: `{decision.get('base_run_id') or '-'}`",
        f"- Reasons: " + ("; ".join(decision.get("reasons") or []) or "none"),
        "",
        "## Requirements",
        "",
        "| Requirement | OK | Actual | Limit / expected | Detail |",
        "|---|---|---|---|---|",
    ]
    for req in decision.get("requirements") or []:
        lines.append(
            f"| `{req.get('name')}` | {'yes' if req.get('ok') else '**no**'} | "
            f"`{req.get('actual')}` | `{req.get('expected', req.get('limit', ''))}` | "
            f"{req.get('detail', '')} |"
        )
    if evidence:
        gate_adapter = evidence.get("gate_adapter") or {}
        adapter_label = gate_adapter.get("adapter") or "(空槽)"
        delegates_to = gate_adapter.get("delegates_to") or "-"
        lines += ["", "## evidence-gate adapter boundary", "",
                  f"- adapter: `{adapter_label}` → `{delegates_to}`",
                  f"- rules inlined in eval_platform: `{gate_adapter.get('rules_inlined')}`",
                  f"- available: `{gate_adapter.get('available')}` "
                  f"({gate_adapter.get('reason') or 'not configured'})",
                  f"- evidence id: `{evidence.get('evidence_id')}`"]
    lines.append("")
    return "\n".join(lines)


def render_run_report(run: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "format": REPORT_FORMAT,
        "kind": "run",
        "generated_at": now_iso(),
        "markdown": render_run_markdown(run),
        "run": dict(run),
    }


def write_run_report(workspace: str | Path, run: Mapping[str, Any], *, out_dir: str | Path | None = None) -> dict[str, str]:
    from .runner import run_dir

    directory = Path(out_dir).expanduser().resolve() if out_dir else run_dir(workspace, str(run.get("run_id") or ""))
    directory.mkdir(parents=True, exist_ok=True)
    report = render_run_report(run)
    json_path = directory / "report.json"
    md_path = directory / "report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    md_path.write_text(report["markdown"], encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}


def write_compare_report(
    workspace: str | Path,
    comparison: Mapping[str, Any],
    *,
    out_dir: str | Path | None = None,
) -> dict[str, str]:
    base = safe_name((comparison.get("base") or {}).get("run_id"))
    cand = safe_name((comparison.get("candidate") or {}).get("run_id"))
    directory = Path(out_dir).expanduser().resolve() if out_dir else reports_dir(workspace)
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"compare_{base}__{cand}"
    payload = {
        "format": REPORT_FORMAT,
        "kind": "compare",
        "generated_at": now_iso(),
        "markdown": render_compare_markdown(comparison),
        "comparison": dict(comparison),
    }
    json_path = directory / f"{stem}.json"
    md_path = directory / f"{stem}.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    md_path.write_text(payload["markdown"], encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}


def write_evidence_report(
    workspace: str | Path,
    evidence: Mapping[str, Any],
    *,
    out_dir: str | Path | None = None,
) -> dict[str, str]:
    directory = Path(out_dir).expanduser().resolve() if out_dir else evidence_dir(workspace)
    directory.mkdir(parents=True, exist_ok=True)
    evidence_id = safe_name(evidence.get("evidence_id"))
    decision = evidence.get("gate") if isinstance(evidence.get("gate"), Mapping) else {}
    json_path = directory / f"{evidence_id}.json"
    md_path = directory / f"{evidence_id}.md"
    json_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    md_path.write_text(render_gate_markdown(decision, evidence), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}


__all__ = [
    "EVIDENCE_SUBDIR",
    "REPORTS_SUBDIR",
    "evidence_dir",
    "render_compare_markdown",
    "render_gate_markdown",
    "render_run_markdown",
    "render_run_report",
    "reports_dir",
    "safe_name",
    "write_compare_report",
    "write_evidence_report",
    "write_run_report",
]
