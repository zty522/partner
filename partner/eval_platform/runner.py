"""Deterministic suite runner with persisted results, traces, cost and replay.

Persistence layout (``<workspace>/state/eval_platform/``)::

    runs/<run_id>/result.json     full RunResult (checks, summary, cost, trace)
    runs/<run_id>/trace.jsonl     one line per trace step (start/end per check)
    runs/<run_id>/replay.json     written by replay (original run untouched)
    runs/index.jsonl              append-only run index
    suites/<suite_id>/v<N>.json   workspace-registered suites

The runner never calls a model for deterministic suites; ``cost`` records
``model_calls=0`` and ``cost_usd=0.0`` with an explicit source.  An optional
supplemental judge (see :mod:`partner.eval_platform.judge`) may add usage but
never changes pass/fail.
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence

from .checks import known_impls, run_impl
from .judge import Judge, run_supplemental_judge
from .models import (
    CheckResult,
    RunResult,
    checks_digest_of,
    compute_summary,
    now_iso,
    now_ts,
    sha256_json,
    suite_checks_digest,
    suite_digest,
    suite_version_of,
)
from .registry import SuiteNotFoundError, SuiteRegistry

RUNS_SUBDIR = Path("state/eval_platform/runs")
MAX_TRACE_STEPS = 2000


def runs_dir(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / RUNS_SUBDIR


def run_dir(workspace: str | Path, run_id: str) -> Path:
    return runs_dir(workspace) / run_id


def load_run(workspace: str | Path, run_id: str) -> dict[str, Any] | None:
    if not run_id or "/" in run_id or "\\" in run_id or run_id in {".", ".."}:
        return None
    path = run_dir(workspace, run_id) / "result.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _trace_step(seq: int, t0: float, phase: str, **fields: Any) -> dict[str, Any]:
    step = {"seq": seq, "ts": now_iso(), "offset_ms": round((time.perf_counter() - t0) * 1000, 3),
            "phase": phase}
    step.update(fields)
    return step


class EvalRunner:
    """Execute one versioned suite deterministically and persist the result."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        registry: SuiteRegistry | None = None,
        judge: Judge | None = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.registry = registry or SuiteRegistry(self.workspace)
        self.judge = judge

    def run_suite(
        self,
        suite_id: str,
        version: int | str | None = None,
        *,
        seed: int = 0,
        config: Mapping[str, Any] | None = None,
        persist: bool = True,
        run_id: str | None = None,
        suite: Mapping[str, Any] | None = None,
    ) -> RunResult:
        active = dict(suite) if suite is not None else self.registry.get_suite(suite_id, version)
        problems = self._validate_checks(active)
        if problems:
            raise ValueError("suite check problems: " + "; ".join(problems))
        effective_config = {**dict(active.get("config") or {}), **dict(config or {})}
        t0 = time.perf_counter()
        started_iso = now_iso()
        run_id = run_id or f"run_{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}_{uuid.uuid4().hex[:6]}"
        trace: list[dict[str, Any]] = []
        checks: list[dict[str, Any]] = []
        trace.append(_trace_step(1, t0, "suite_start", suite_id=active["suite_id"],
                                 suite_version=suite_version_of(active), run_id=run_id,
                                 seed=seed, checks=len(active.get("checks") or [])))
        seq = 2
        for spec in active.get("checks") or []:
            check_id = str(spec["check_id"])
            impl = str(spec["impl"])
            start = time.perf_counter()
            trace.append(_trace_step(seq, t0, "check_start", check_id=check_id, impl=impl))
            seq += 1
            error = ""
            detail: Any = None
            ok = False
            try:
                outcome = run_impl(impl, spec.get("params") or {}, {"workspace": str(self.workspace)})
                ok = bool(outcome.get("ok"))
                detail = outcome.get("detail")
            except Exception as exc:  # noqa: BLE001 - check crashes are recorded as failures
                error = f"{type(exc).__name__}: {exc}"
                detail = {"error": error}
            duration_ms = round((time.perf_counter() - start) * 1000, 3)
            result = CheckResult(
                check_id=check_id,
                impl=impl,
                kind=str(spec.get("kind") or "deterministic"),
                ok=ok and not error,
                duration_ms=duration_ms,
                detail=detail,
                detail_digest=sha256_json(detail) if detail is not None else "",
                error=error,
                severity=str(spec.get("severity") or "error"),
                weight=float(spec.get("weight") or 1.0),
            )
            checks.append(result.to_dict())
            trace.append(_trace_step(seq, t0, "check_end", check_id=check_id, ok=result.ok,
                                     duration_ms=duration_ms, detail_digest=result.detail_digest,
                                     error=error))
            seq += 1

        # Supplemental judge (disabled by default; never affects pass/fail).
        judge_cfg = effective_config.get("judge") if isinstance(effective_config.get("judge"), Mapping) else {}
        supplemental = run_supplemental_judge(
            self.judge, active, checks, enabled=bool(judge_cfg.get("enabled"))
        )
        judge_usage = supplemental.get("usage") if isinstance(supplemental.get("usage"), Mapping) else {}
        model_calls = int(judge_usage.get("model_calls") or 0)
        tokens_in = int(judge_usage.get("tokens_in") or 0)
        tokens_out = int(judge_usage.get("tokens_out") or 0)
        per_call = 0.0
        cost_model = effective_config.get("cost_model") if isinstance(effective_config.get("cost_model"), Mapping) else {}
        if cost_model.get("per_model_call_usd") is not None:
            per_call = float(cost_model["per_model_call_usd"])
        cost = {
            "model_calls": model_calls,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost_usd": round(model_calls * per_call, 6),
            "currency": "USD",
            "source": "deterministic" if model_calls == 0 else "supplemental_judge",
            "estimated": True,
        }
        summary = compute_summary(checks)
        duration_ms = round((time.perf_counter() - t0) * 1000, 3)
        trace.append(_trace_step(seq, t0, "suite_end", checks_digest=checks_digest_of(checks),
                                 ok=summary["ok"], duration_ms=duration_ms))
        run = RunResult(
            run_id=run_id,
            suite_id=str(active["suite_id"]),
            suite_version=suite_version_of(active),
            suite_digest=suite_digest(active),
            checks_digest=checks_digest_of(checks),
            checks=checks,
            summary=summary,
            duration_ms=duration_ms,
            cost=cost,
            trace=trace[:MAX_TRACE_STEPS],
            created_at=started_iso,
            finished_at=now_iso(),
            seed=int(seed),
            config=effective_config,
            supplemental=supplemental,
        )
        if persist:
            self._persist(run)
        return run

    def _validate_checks(self, suite: Mapping[str, Any]) -> list[str]:
        known = known_impls()
        problems: list[str] = []
        for check in suite.get("checks") or []:
            impl = check.get("impl")
            if impl not in known:
                problems.append(f"{check.get('check_id')}: unknown impl {impl!r}")
        return problems

    def _persist(self, run: RunResult) -> Path:
        directory = run_dir(self.workspace, run.run_id)
        directory.mkdir(parents=True, exist_ok=True)
        payload = run.to_dict()
        tmp = directory / "result.json.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(directory / "result.json")
        trace_path = directory / "trace.jsonl"
        trace_path.write_text(
            "\n".join(json.dumps(step, ensure_ascii=False, sort_keys=True) for step in run.trace) + "\n",
            encoding="utf-8",
        )
        index_path = runs_dir(self.workspace) / "index.jsonl"
        index_path.parent.mkdir(parents=True, exist_ok=True)
        summary_line = {
            "run_id": run.run_id,
            "suite_id": run.suite_id,
            "suite_version": run.suite_version,
            "suite_digest": run.suite_digest,
            "checks_digest": run.checks_digest,
            "ok": run.summary.get("ok"),
            "passed": run.summary.get("passed"),
            "failed": run.summary.get("failed"),
            "total": run.summary.get("total"),
            "pass_rate": run.summary.get("pass_rate"),
            "duration_ms": round(run.duration_ms, 3),
            "cost_usd": run.cost.get("cost_usd", 0.0),
            "created_at": run.created_at,
            "seed": run.seed,
            "result_sha256": payload.get("result_sha256", ""),
        }
        with index_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(summary_line, ensure_ascii=False, sort_keys=True) + "\n")
        return directory

    # -- replay -----------------------------------------------------------
    def replay_run(self, run_id: str, *, persist_report: bool = True) -> dict[str, Any]:
        """Re-run a persisted run's suite and compare check outcomes/digests."""
        original = load_run(self.workspace, run_id)
        if original is None:
            raise FileNotFoundError(f"run not found: {run_id}")
        suite_id = str(original.get("suite_id") or "")
        version = int(original.get("suite_version") or 0) or None
        t0 = time.perf_counter()
        replay = self.run_suite(
            suite_id, version, seed=int(original.get("seed") or 0),
            config=original.get("config") or {}, persist=False,
        )
        orig_checks = {str(c.get("check_id")): c for c in original.get("checks") or []}
        new_checks = {str(c.get("check_id")): c for c in replay.checks}
        differences: list[dict[str, Any]] = []
        for cid in sorted(set(orig_checks) | set(new_checks)):
            a, b = orig_checks.get(cid), new_checks.get(cid)
            if a is None:
                differences.append({"check_id": cid, "kind": "added", "ok": b.get("ok")})
                continue
            if b is None:
                differences.append({"check_id": cid, "kind": "removed", "ok": a.get("ok")})
                continue
            if bool(a.get("ok")) != bool(b.get("ok")):
                differences.append({"check_id": cid, "kind": "outcome_changed",
                                    "original_ok": a.get("ok"), "replay_ok": b.get("ok")})
            elif str(a.get("detail_digest") or "") != str(b.get("detail_digest") or ""):
                differences.append({"check_id": cid, "kind": "detail_changed",
                                    "original": a.get("detail_digest"),
                                    "replay": b.get("detail_digest")})
        original_digest = str(original.get("checks_digest") or "")
        replay_digest = replay.checks_digest
        report = {
            "format": "partner.eval_platform.replay/v1",
            "run_id": run_id,
            "suite_id": suite_id,
            "suite_version": version,
            "replayed_at": now_iso(),
            "ok": not differences and original_digest == replay_digest,
            "matched": not differences and original_digest == replay_digest,
            "differences": differences,
            "original_checks_digest": original_digest,
            "replay_checks_digest": replay_digest,
            "replay_duration_ms": round((time.perf_counter() - t0) * 1000, 3),
        }
        if persist_report:
            directory = run_dir(self.workspace, run_id)
            (directory / "replay.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
            )
        return report


__all__ = ["EvalRunner", "RUNS_SUBDIR", "load_run", "run_dir", "runs_dir"]
