"""High-level evaluation base facade used by CLI and HTTP API."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from .gate_adapter import EvidenceGateAdapter
from .compare import compare_runs
from .gate import build_evidence, evaluate_gate
from .models import (
    EVAL_SCHEMA_VERSION,
    SuiteValidationError,
    checks_digest_of,
    now_iso,
)
from .registry import (
    SuiteNotFoundError,
    SuiteRegistry,
    diff_suite_versions,
)
from .report import (
    evidence_dir,
    render_run_markdown,
    write_compare_report,
    write_evidence_report,
    write_run_report,
)
from .runner import EvalRunner, load_run, run_dir, runs_dir

RUN_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{3,80}$")


def _validate_run_id(run_id: str) -> str:
    value = str(run_id or "").strip()
    if not RUN_ID_RE.match(value) or value in {".", ".."}:
        raise ValueError(f"invalid run_id: {run_id!r}")
    return value


class EvalPlatform:
    """Versioned suites, deterministic runs, replay, compare, reports and gates."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        registry: SuiteRegistry | None = None,
        judge: Any = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.registry = registry or SuiteRegistry(self.workspace)
        self.runner = EvalRunner(self.workspace, registry=self.registry, judge=judge)

    # -- suites -----------------------------------------------------------
    def list_suites(self, *, suite_id: str = "") -> list[dict[str, Any]]:
        return self.registry.list_suites(suite_id=suite_id)

    def get_suite(self, suite_id: str, version: int | str | None = None) -> dict[str, Any]:
        suite = self.registry.get_suite(suite_id, version)
        described = self.registry._describe(suite)
        return {
            **suite,
            "check_count": described["check_count"],
            "checks_digest": described["checks_digest"],
            "suite_digest": described["digest"],
            "origin": described["origin"],
        }

    def register_suite(self, suite: Mapping[str, Any], *, overwrite: bool = False) -> dict[str, Any]:
        return self.registry.register_suite(suite, overwrite=overwrite)

    # -- runs -------------------------------------------------------------
    def run(
        self,
        suite_id: str,
        version: int | str | None = None,
        *,
        seed: int = 0,
        config: Mapping[str, Any] | None = None,
        save_report: bool = True,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        run = self.runner.run_suite(suite_id, version, seed=seed, config=config, run_id=run_id)
        run_dict = run.to_dict()
        report_paths: dict[str, str] = {}
        if save_report:
            report_paths = write_run_report(self.workspace, run_dict)
        return {"run": run_dict, "report": report_paths or None}

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        safe = _validate_run_id(run_id)
        data = load_run(self.workspace, safe)
        if data is None:
            return None
        data.setdefault("run_id", safe)
        return data

    def list_runs(self, *, limit: int = 20, suite_id: str = "") -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        index_path = runs_dir(self.workspace) / "index.jsonl"
        rows: list[dict[str, Any]] = []
        if index_path.is_file():
            for line in index_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
        else:
            base = runs_dir(self.workspace)
            if base.is_dir():
                for child in sorted(base.iterdir()):
                    result = load_run(self.workspace, child.name)
                    if result is not None:
                        rows.append({
                            "run_id": result.get("run_id"),
                            "suite_id": result.get("suite_id"),
                            "suite_version": result.get("suite_version"),
                            "ok": (result.get("summary") or {}).get("ok"),
                            "passed": (result.get("summary") or {}).get("passed"),
                            "failed": (result.get("summary") or {}).get("failed"),
                            "total": (result.get("summary") or {}).get("total"),
                            "pass_rate": (result.get("summary") or {}).get("pass_rate"),
                            "duration_ms": result.get("duration_ms"),
                            "created_at": result.get("created_at"),
                        })
        if suite_id:
            rows = [row for row in rows if row.get("suite_id") == suite_id]
        rows = list(reversed(rows))
        return rows[:limit]

    # -- replay -----------------------------------------------------------
    def replay(self, run_id: str) -> dict[str, Any]:
        safe = _validate_run_id(run_id)
        if load_run(self.workspace, safe) is None:
            raise FileNotFoundError(f"run not found: {safe}")
        return self.runner.replay_run(safe)

    # -- compare ----------------------------------------------------------
    def _suite_for_run(self, run: Mapping[str, Any]) -> dict[str, Any] | None:
        try:
            return self.registry.get_suite(
                str(run.get("suite_id") or ""), int(run.get("suite_version") or 0) or None
            )
        except (SuiteNotFoundError, ValueError, TypeError):
            return None

    def compare_runs(self, base_run_id: str, candidate_run_id: str, *, save_report: bool = True) -> dict[str, Any]:
        base = self.get_run(base_run_id)
        if base is None:
            raise FileNotFoundError(f"base run not found: {base_run_id}")
        candidate = self.get_run(candidate_run_id)
        if candidate is None:
            raise FileNotFoundError(f"candidate run not found: {candidate_run_id}")
        suite_diff = None
        if (base.get("suite_id") == candidate.get("suite_id")
                and base.get("suite_version") != candidate.get("suite_version")):
            suite_a = self._suite_for_run(base)
            suite_b = self._suite_for_run(candidate)
            if suite_a is not None and suite_b is not None:
                suite_diff = diff_suite_versions(suite_a, suite_b)
        comparison = compare_runs(base, candidate, suite_diff=suite_diff)
        report_paths = write_compare_report(self.workspace, comparison) if save_report else None
        return {"comparison": comparison, "report": report_paths}

    def compare_versions(
        self,
        suite_id: str,
        version_a: int | str,
        version_b: int | str,
        *,
        seed: int = 0,
        save_report: bool = True,
    ) -> dict[str, Any]:
        base = self.run(suite_id, version_a, seed=seed)
        candidate = self.run(suite_id, version_b, seed=seed)
        suite_a = self.registry.get_suite(suite_id, version_a)
        suite_b = self.registry.get_suite(suite_id, version_b)
        comparison = compare_runs(
            base["run"], candidate["run"], suite_diff=diff_suite_versions(suite_a, suite_b)
        )
        report_paths = write_compare_report(self.workspace, comparison) if save_report else None
        return {
            "base_run": base["run"],
            "candidate_run": candidate["run"],
            "comparison": comparison,
            "report": report_paths,
        }

    # -- gate / evidence --------------------------------------------------
    def gate(
        self,
        run_id: str,
        *,
        base_run_id: str | None = None,
        thresholds: Mapping[str, Any] | None = None,
        save_evidence: bool = True,
        gate_adapter: EvidenceGateAdapter | None = None,
    ) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run is None:
            raise FileNotFoundError(f"run not found: {run_id}")
        suite = self._suite_for_run(run)
        base_run = None
        comparison = None
        if base_run_id:
            base_run = self.get_run(base_run_id)
            if base_run is None:
                raise FileNotFoundError(f"base run not found: {base_run_id}")
            suite_diff = None
            if base_run.get("suite_id") == run.get("suite_id") and base_run.get("suite_version") != run.get("suite_version"):
                suite_a, suite_b = self._suite_for_run(base_run), self._suite_for_run(run)
                if suite_a is not None and suite_b is not None:
                    suite_diff = diff_suite_versions(suite_a, suite_b)
            comparison = compare_runs(base_run, run, suite_diff=suite_diff)
        decision = evaluate_gate(
            run, suite=suite, base_run=base_run, thresholds=thresholds, comparison=comparison
        )
        evidence = build_evidence(
            run, decision, suite=suite, comparison=comparison, gate_adapter=gate_adapter
        )
        paths: dict[str, str] = {}
        if save_evidence:
            paths = write_evidence_report(self.workspace, evidence)
        return {
            "decision": decision,
            "evidence": evidence,
            "evidence_paths": paths or None,
            "comparison": comparison,
        }

    def run_and_gate(
        self,
        suite_id: str,
        version: int | str | None = None,
        *,
        seed: int = 0,
        config: Mapping[str, Any] | None = None,
        base_run_id: str | None = None,
        thresholds: Mapping[str, Any] | None = None,
        save_evidence: bool = True,
    ) -> dict[str, Any]:
        result = self.run(suite_id, version, seed=seed, config=config)
        gated = self.gate(result["run"]["run_id"], base_run_id=base_run_id,
                          thresholds=thresholds, save_evidence=save_evidence)
        return {**result, **gated}

    # -- reports ----------------------------------------------------------
    def report(self, run_id: str, *, fmt: str = "both", out: str | Path | None = None) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run is None:
            raise FileNotFoundError(f"run not found: {run_id}")
        paths = write_run_report(self.workspace, run)
        markdown = render_run_markdown(run)
        result: dict[str, Any] = {"run_id": run_id, "paths": paths, "format": fmt}
        if fmt in {"md", "markdown", "both"}:
            result["markdown"] = markdown
        if fmt in {"json", "both"}:
            result["json"] = {"format": "eval_platform/report/v1", "kind": "run",
                              "generated_at": now_iso(), "run": run, "markdown": markdown}
        if out:
            target = Path(out).expanduser().resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            if fmt in {"md", "markdown"} or (fmt == "both" and target.suffix.lower() in {".md", ".markdown"}):
                target.write_text(markdown, encoding="utf-8")
            else:
                target.write_text(json.dumps(result["json"], ensure_ascii=False, indent=2, sort_keys=True),
                                  encoding="utf-8")
            result["out"] = str(target)
        return result

    def list_evidence(self, *, limit: int = 20) -> list[dict[str, Any]]:
        base = evidence_dir(self.workspace)
        rows: list[dict[str, Any]] = []
        if not base.is_dir():
            return rows
        for path in sorted(base.glob("*.json"), reverse=True)[:limit]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            rows.append({
                "evidence_id": data.get("evidence_id"),
                "created_at": data.get("created_at"),
                "run_id": (data.get("run") or {}).get("run_id"),
                "suite_id": (data.get("run") or {}).get("suite_id"),
                "suite_version": (data.get("run") or {}).get("suite_version"),
                "verdict": (data.get("gate") or {}).get("verdict"),
                "exit_code": (data.get("gate") or {}).get("exit_code"),
            })
        return rows

    def get_evidence(self, evidence_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,120}", str(evidence_id or "")):
            raise ValueError("invalid evidence_id")
        path = evidence_dir(self.workspace) / f"{evidence_id}.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None


__all__ = ["EvalPlatform", "RUN_ID_RE"]
