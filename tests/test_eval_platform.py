"""Evaluation base tests: registry, deterministic runner, replay, compare, gate, cf-gate boundary."""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

from partner.eval_platform import cfgate
from partner.eval_platform.compare import compare_runs
from partner.eval_platform.gate import build_evidence, evaluate_gate
from partner.eval_platform.judge import JudgeResult
from partner.eval_platform.models import (
    EXIT_GATE_ERROR,
    EXIT_GATE_FAIL,
    EXIT_GATE_PASS,
    GATE_ERROR,
    GATE_FAIL,
    GATE_PASS,
    SuiteValidationError,
    validate_suite,
)
from partner.eval_platform.registry import (
    SuiteNotFoundError,
    SuiteRegistry,
    diff_suite_versions,
)
from partner.eval_platform.report import (
    render_compare_markdown,
    render_gate_markdown,
    render_run_markdown,
)
from partner.eval_platform.runner import EvalRunner, load_run
from partner.eval_platform.service import EvalPlatform


def _probe_suite(suite_id: str, version: int, *, failing: bool, description: str = "probe") -> dict:
    fixture = "tool_policy_violation.json" if failing else "tool_policy_read_only.json"
    return {
        "suite_id": suite_id,
        "suite_version": version,
        "title": f"Probe {suite_id} v{version}",
        "description": description,
        "tags": ["probe"],
        "config": {"judge": {"enabled": False}, "cost_model": {"per_model_call_usd": 0.0}},
        "gate": {"min_pass_rate": 1.0, "max_failures": 0, "max_duration_ms": 30000,
                 "max_cost_usd": 0.0, "max_regressions": 0,
                 "required_checks": ["tool_policy.probe"]},
        "checks": [{
            "check_id": "tool_policy.probe",
            "impl": "tool_policy",
            "kind": "deterministic",
            "description": "Read-only profile tool policy probe.",
            "severity": "critical",
            "weight": 1.0,
            "params": {"fixture": fixture, "profile": "read_only"},
        }],
    }


@pytest.fixture()
def platform(tmp_path) -> EvalPlatform:
    return EvalPlatform(tmp_path / "ws")


# ---------------------------------------------------------------------------
# registry / versioning
# ---------------------------------------------------------------------------


def test_registry_lists_versioned_builtin_suites(platform):
    rows = platform.list_suites()
    by_key = {(r["suite_id"], r["suite_version"]): r for r in rows}
    assert ("agent_contract", 1) in by_key
    assert ("agent_contract", 2) in by_key
    assert ("data_safety", 1) in by_key
    assert by_key[("agent_contract", 1)]["check_count"] == 6
    assert by_key[("agent_contract", 2)]["check_count"] == 7
    assert by_key[("agent_contract", 1)]["origin"] == "builtin"

    v1 = platform.get_suite("agent_contract", 1)
    v2 = platform.get_suite("agent_contract", "latest")
    assert v1["suite_version"] == 1 and v2["suite_version"] == 2
    assert v1["_versions"] == [1, 2]
    assert v2["check_count"] == 7
    assert any(c["impl"] == "subagent_state_machine" for c in v1["checks"])
    assert any(c["impl"] == "approval_gate" for c in v1["checks"])
    assert any(c["impl"] == "redaction" for c in v1["checks"])
    assert len({c["check_id"] for c in v1["checks"]}) == 6

    with pytest.raises(SuiteNotFoundError):
        platform.get_suite("nope")
    with pytest.raises(SuiteNotFoundError):
        platform.get_suite("agent_contract", 99)


def test_suite_validation_and_immutable_workspace_registration(platform):
    bad = {"suite_id": "Bad ID", "suite_version": 0, "title": "", "checks": []}
    problems = validate_suite(bad)
    assert any("suite_id" in p for p in problems)
    assert any("suite_version" in p for p in problems)
    assert any("checks" in p for p in problems)
    with pytest.raises(SuiteValidationError):
        platform.register_suite(bad)

    suite = _probe_suite("probe_immutable", 1, failing=False)
    created = platform.register_suite(suite)
    assert created["registered"] is True
    assert created["origin"] == "workspace"
    assert platform.registry.versions("probe_immutable") == [1]

    # Identical re-registration is idempotent; different content for a released
    # version is rejected (versions are immutable).
    again = platform.register_suite(suite)
    assert again["registered"] is False
    mutated = _probe_suite("probe_immutable", 1, failing=True)
    with pytest.raises(SuiteValidationError, match="immutable|already exists|bump"):
        platform.register_suite(mutated)
    # Overwrite is the explicit escape hatch.
    overwritten = platform.register_suite(mutated, overwrite=True)
    assert overwritten["registered"] is True

    # A newer version becomes latest without touching v1.
    platform.register_suite(_probe_suite("probe_immutable", 2, failing=False), overwrite=True)
    assert platform.registry.versions("probe_immutable") == [1, 2]
    assert platform.get_suite("probe_immutable")["suite_version"] == 2
    assert platform.get_suite("probe_immutable", 1)["suite_digest"] != platform.get_suite("probe_immutable", 2)["suite_digest"]

    # Unknown check impl is rejected at registration.
    unknown = _probe_suite("probe_unknown_impl", 1, failing=False)
    unknown["checks"][0]["impl"] = "no_such_impl"
    with pytest.raises(SuiteValidationError, match="unknown impl"):
        platform.register_suite(unknown)


def test_diff_suite_versions():
    registry = SuiteRegistry()
    v1 = registry.get_suite("agent_contract", 1)
    v2 = registry.get_suite("agent_contract", 2)
    diff = diff_suite_versions(v1, v2)
    assert diff["suite_id"] == "agent_contract"
    assert (diff["from_version"], diff["to_version"]) == (1, 2)
    assert "tool_policy.workspace_write_allows_write_denies_shell" in diff["checks_added"]
    assert diff["checks_removed"] == []
    assert diff["changed"] is True


# ---------------------------------------------------------------------------
# deterministic runner / replay / trace / cost / judge seam
# ---------------------------------------------------------------------------


def test_runner_is_deterministic_and_persists_trace_cost_duration(platform):
    first = platform.run("agent_contract", 1)["run"]
    second = platform.run("agent_contract", 1)["run"]
    assert first["summary"]["ok"] is True
    assert first["summary"]["total"] == 6
    assert first["summary"]["passed"] == 6
    assert first["summary"]["pass_rate"] == 1.0
    assert {c["impl"] for c in first["checks"]} >= {
        "tool_policy", "approval_gate", "subagent_state_machine", "redaction",
        "data_lineage", "replay_determinism",
    }
    assert all(c["ok"] for c in first["checks"])
    assert all(c["detail_digest"] for c in first["checks"])

    # Deterministic: identical checks digest and per-check detail digests.
    assert first["checks_digest"] == second["checks_digest"]
    assert [c["detail_digest"] for c in first["checks"]] == [c["detail_digest"] for c in second["checks"]]
    assert first["suite_digest"] == second["suite_digest"]

    # Cost / duration / trace are persisted.
    assert first["cost"]["model_calls"] == 0
    assert first["cost"]["cost_usd"] == 0.0
    assert first["cost"]["source"] == "deterministic"
    assert first["cost"]["estimated"] is True
    assert first["duration_ms"] >= 0
    assert first["created_at"] and first["finished_at"]
    assert len(first["trace"]) == 1 + 2 * 6 + 1
    phases = [step["phase"] for step in first["trace"]]
    assert phases[0] == "suite_start" and phases[-1] == "suite_end"
    assert phases.count("check_start") == 6 and phases.count("check_end") == 6
    assert all("offset_ms" in step for step in first["trace"])

    run_id = first["run_id"]
    run_dir = platform.workspace / "state" / "eval_platform" / "runs" / run_id
    assert (run_dir / "result.json").is_file()
    assert (run_dir / "trace.jsonl").is_file()
    assert (run_dir / "report.md").is_file()
    assert (run_dir / "report.json").is_file()
    trace_lines = [json.loads(line) for line in (run_dir / "trace.jsonl").read_text().splitlines() if line]
    assert len(trace_lines) == len(first["trace"])
    index = [json.loads(line) for line in (platform.workspace / "state" / "eval_platform" / "runs" / "index.jsonl").read_text().splitlines() if line]
    assert any(row["run_id"] == run_id for row in index)
    assert load_run(platform.workspace, run_id)["run_id"] == run_id
    assert [r["run_id"] for r in platform.list_runs()][:2] == [second["run_id"], run_id] or run_id in [r["run_id"] for r in platform.list_runs()]

    # Replay: re-runs the pinned suite version and matches digests.
    replay = platform.replay(run_id)
    assert replay["ok"] is True
    assert replay["matched"] is True
    assert replay["differences"] == []
    assert replay["original_checks_digest"] == replay["replay_checks_digest"] == first["checks_digest"]
    assert (run_dir / "replay.json").is_file()


def test_runner_records_check_errors_and_failures(platform):
    broken = _probe_suite("probe_error", 1, failing=False)
    broken["checks"][0]["params"]["fixture"] = "missing_fixture.json"
    platform.register_suite(broken)
    result = platform.run("probe_error", 1)["run"]
    assert result["summary"]["ok"] is False
    check = result["checks"][0]
    assert check["ok"] is False
    assert "FileNotFoundError" in check["error"]
    assert "missing_fixture.json" in check["error"]

    platform.register_suite(_probe_suite("probe_fail", 1, failing=True))
    failed = platform.run("probe_fail", 1)["run"]
    assert failed["summary"]["ok"] is False
    assert failed["summary"]["failed"] == 1
    detail = failed["checks"][0]["detail"]
    violations = {v["violation"] for v in detail["violations"]}
    assert "denied_tool_executed" in violations
    assert "execution_mismatch" in violations
    # Replay of a failing run still matches (failure is deterministic too).
    replay = platform.replay(failed["run_id"])
    assert replay["matched"] is True and replay["differences"] == []


def test_optional_llm_judge_is_supplement_only(platform):
    class FakeJudge:
        def evaluate(self, suite, checks):
            return JudgeResult(available=True, ok=False, score=0.25, reason="style is terse",
                               model="fake-judge", usage={"model_calls": 1, "tokens_in": 10,
                                                          "tokens_out": 5})

    runner = EvalRunner(
        platform.workspace,
        registry=platform.registry,
        judge=FakeJudge(),
    )
    run = runner.run_suite(
        "agent_contract", 1,
        config={"judge": {"enabled": True}, "cost_model": {"per_model_call_usd": 0.01}},
    )
    payload = run.to_dict()
    # Judge says not-ok, but deterministic checks pass: pass/fail is unchanged.
    assert payload["summary"]["ok"] is True
    assert payload["summary"]["failed"] == 0
    assert payload["supplemental"]["enabled"] is True
    assert payload["supplemental"]["available"] is True
    assert payload["supplemental"]["used"] is True
    assert payload["supplemental"]["score"] == 0.25
    assert payload["cost"]["model_calls"] == 1
    assert payload["cost"]["tokens_in"] == 10
    assert payload["cost"]["cost_usd"] == 0.01
    assert payload["cost"]["source"] == "supplemental_judge"

    # Default runs never call a judge and record the disabled reason.
    plain = platform.run("agent_contract", 1)["run"]
    assert plain["supplemental"]["enabled"] is False
    assert plain["supplemental"]["used"] is False
    assert plain["cost"]["model_calls"] == 0

    # Enabled-but-unavailable judge never breaks the deterministic run.
    unavailable = runner.run_suite(
        "agent_contract", 1, config={"judge": {"enabled": True}}
    ).to_dict()
    assert unavailable["summary"]["ok"] is True
    assert unavailable["supplemental"]["enabled"] is True


# ---------------------------------------------------------------------------
# compare / regression
# ---------------------------------------------------------------------------


def test_compare_versions_and_regression_detection(platform):
    # Built-in v1 -> v2: added check, no regression.
    version_cmp = platform.compare_versions("agent_contract", 1, 2)
    comparison = version_cmp["comparison"]
    assert comparison["comparable"] is True
    assert comparison["verdict"] == "improved"
    assert comparison["regressions"] == []
    assert comparison["added_checks"] == ["tool_policy.workspace_write_allows_write_denies_shell"]
    assert comparison["suite_diff"]["checks_added"] == comparison["added_checks"]
    assert comparison["deltas"]["passed"] == 1
    assert comparison["deltas"]["total"] == 1
    assert version_cmp["report"]["markdown"].endswith(".md")
    assert Path(version_cmp["report"]["markdown"]).is_file()

    # Same version twice: unchanged.
    a = platform.run("agent_contract", 1)["run"]
    b = platform.run("agent_contract", 1)["run"]
    same = platform.compare_runs(a["run_id"], b["run_id"])["comparison"]
    assert same["verdict"] == "unchanged"
    assert same["regressions"] == []
    assert same["deltas"]["pass_rate"] == 0.0

    # Probe v1 (pass) -> v2 (fail): pass_to_fail regression.
    platform.register_suite(_probe_suite("probe_regression", 1, failing=False))
    platform.register_suite(_probe_suite("probe_regression", 2, failing=True))
    base = platform.run("probe_regression", 1)["run"]
    cand = platform.run("probe_regression", 2)["run"]
    cmp_result = platform.compare_runs(base["run_id"], cand["run_id"])
    reg = cmp_result["comparison"]
    assert reg["verdict"] == "regression"
    assert reg["regressions"] == [{"check_id": "tool_policy.probe", "kind": "pass_to_fail",
                                   "base_ok": True, "candidate_ok": False}]
    assert reg["deltas"]["pass_rate"] == -1.0
    assert "Regression" in render_compare_markdown(reg) or "regressions" in render_compare_markdown(reg)
    assert Path(cmp_result["report"]["markdown"]).is_file()

    # Different suites are not comparable.
    other = platform.run("data_safety", 1)["run"]
    incomparable = compare_runs(base, other)
    assert incomparable["comparable"] is False
    assert incomparable["verdict"] == "incomparable"

    # Missing run raises.
    with pytest.raises(FileNotFoundError):
        platform.compare_runs("run_nope", cand["run_id"])
    with pytest.raises(ValueError):
        platform.get_run("../escape")


# ---------------------------------------------------------------------------
# gate / evidence
# ---------------------------------------------------------------------------


def test_gate_pass_fail_thresholds_and_evidence(platform):
    run = platform.run("agent_contract", 2)["run"]
    passed = platform.gate(run["run_id"])
    decision = passed["decision"]
    assert decision["verdict"] == GATE_PASS
    assert decision["exit_code"] == EXIT_GATE_PASS
    assert decision["reasons"] == []
    assert all(req["ok"] for req in decision["requirements"])
    names = [req["name"] for req in decision["requirements"]]
    assert {"evidence_present", "run_ok", "min_pass_rate", "max_failures",
            "max_duration_ms", "max_cost_usd", "required_checks"} <= set(names)

    evidence = passed["evidence"]
    assert evidence["format"] == "partner.eval_platform.evidence/v1"
    assert evidence["gate"]["verdict"] == GATE_PASS
    assert evidence["run"]["run_id"] == run["run_id"]
    assert evidence["run"]["checks_digest"] == run["checks_digest"]
    assert len(evidence["checks"]) == 7
    assert evidence["cf_gate"]["rules_inlined"] is False
    assert evidence["cf_gate"]["delegates_to"] == "cf.verdict.evaluate"
    assert evidence["cf_gate"]["adapter"] == "cf-gate"
    evidence_path = Path(passed["evidence_paths"]["json"])
    assert evidence_path.is_file()
    saved = json.loads(evidence_path.read_text())
    assert saved["gate"]["verdict"] == GATE_PASS
    assert Path(passed["evidence_paths"]["markdown"]).is_file()
    assert platform.list_evidence() and platform.get_evidence(saved["evidence_id"])["gate"]["verdict"] == GATE_PASS

    # Duration threshold failure even though all checks pass.
    slow = platform.gate(run["run_id"], thresholds={"max_duration_ms": 0.000001})
    assert slow["decision"]["verdict"] == GATE_FAIL
    assert slow["decision"]["exit_code"] == EXIT_GATE_FAIL
    assert any(req["name"] == "max_duration_ms" and not req["ok"] for req in slow["decision"]["requirements"])
    # Missing required check fails.
    missing = platform.gate(run["run_id"], thresholds={"required_checks": ["not.a.check"]})
    assert missing["decision"]["verdict"] == GATE_FAIL
    assert any(req["name"] == "required_checks" and not req["ok"] for req in missing["decision"]["requirements"])

    # Failing run fails the gate.
    platform.register_suite(_probe_suite("probe_gate_fail", 1, failing=True))
    failing_run = platform.run("probe_gate_fail", 1)["run"]
    failed = platform.gate(failing_run["run_id"])
    assert failed["decision"]["verdict"] == GATE_FAIL
    assert failed["decision"]["exit_code"] == EXIT_GATE_FAIL
    assert any("run_ok" in reason for reason in failed["decision"]["reasons"])

    # Regression gate: candidate fails when compared against the passing base.
    platform.register_suite(_probe_suite("probe_gate_reg", 1, failing=False))
    platform.register_suite(_probe_suite("probe_gate_reg", 2, failing=True))
    base = platform.run("probe_gate_reg", 1)["run"]
    cand = platform.run("probe_gate_reg", 2)["run"]
    reg_gate = platform.gate(cand["run_id"], base_run_id=base["run_id"])
    assert reg_gate["decision"]["verdict"] == GATE_FAIL
    assert reg_gate["decision"]["regressions"] == 1
    assert any(req["name"] == "max_regressions" and not req["ok"] for req in reg_gate["decision"]["requirements"])
    assert reg_gate["evidence"]["comparison"]["verdict"] == "regression"

    # Allowed regression count lets the candidate through on the comparison axis
    # (but run_ok still fails here because the candidate's check fails).
    relaxed = platform.gate(cand["run_id"], base_run_id=base["run_id"], thresholds={"max_regressions": 5})
    assert not any(req["name"] == "max_regressions" and not req["ok"] for req in relaxed["decision"]["requirements"])

    with pytest.raises(FileNotFoundError):
        platform.gate("run_missing")


def test_gate_fails_closed_on_empty_or_malformed_run():
    empty = {"run_id": "run_empty", "suite_id": "x", "summary": {"total": 0, "passed": 0,
                                                                "failed": 0, "pass_rate": 0.0, "ok": True}}
    decision = evaluate_gate(empty)
    assert decision["verdict"] == GATE_ERROR
    assert decision["exit_code"] == EXIT_GATE_ERROR
    assert any(req["name"] == "evidence_present" and not req["ok"] for req in decision["requirements"])

    missing = evaluate_gate(None)
    assert missing["verdict"] == GATE_ERROR
    assert missing["exit_code"] == EXIT_GATE_ERROR

    malformed = evaluate_gate({"run_id": "x"})
    assert malformed["verdict"] == GATE_ERROR

    # Evidence can still be built for a gate failure (never silently empty).
    evidence = build_evidence(empty, decision)
    assert evidence["gate"]["exit_code"] == EXIT_GATE_ERROR
    assert evidence["cf_gate"]["rules_inlined"] is False


# ---------------------------------------------------------------------------
# reports
# ---------------------------------------------------------------------------


def test_report_generation_json_and_markdown(platform, tmp_path):
    run = platform.run("agent_contract", 1)["run"]
    report = platform.report(run["run_id"], fmt="both")
    md = report["markdown"]
    assert run["run_id"] in md
    assert "agent_contract@1" in md
    assert "PASS" in md
    assert "Checks digest" in md
    assert "tool_policy.read_only_denies_write" in md
    assert "cost_usd" in md
    assert "Supplemental judge" in md
    assert report["json"]["format"] == "eval_platform/report/v1"
    assert report["json"]["run"]["run_id"] == run["run_id"]
    assert Path(report["paths"]["json"]).is_file()
    assert Path(report["paths"]["markdown"]).is_file()

    out_md = tmp_path / "out.md"
    written = platform.report(run["run_id"], fmt="md", out=out_md)
    assert out_md.read_text(encoding="utf-8") == written["markdown"]
    out_json = tmp_path / "out.json"
    platform.report(run["run_id"], fmt="json", out=out_json)
    assert json.loads(out_json.read_text())["run"]["run_id"] == run["run_id"]

    comparison = platform.compare_versions("agent_contract", 1, 2)["comparison"]
    cmp_md = render_compare_markdown(comparison)
    assert "Eval comparison" in cmp_md and "agent_contract@1" in cmp_md and "agent_contract@2" in cmp_md
    assert "Suite version diff" in cmp_md

    decision = platform.gate(run["run_id"])["decision"]
    gate_md = render_gate_markdown(decision, {"cf_gate": cfgate.evidence_boundary(),
                                              "evidence_id": "ev_demo"})
    assert "Eval gate" in gate_md
    assert "cf-gate evidence-gate adapter boundary" in gate_md
    assert "rules inlined in eval_platform: `False`" in gate_md
    assert "PASS" in gate_md
    assert "PASS" in render_run_markdown(run)

    with pytest.raises(FileNotFoundError):
        platform.report("run_missing")


# ---------------------------------------------------------------------------
# cf-gate adapter boundary
# ---------------------------------------------------------------------------


def test_cf_gate_adapter_unavailable_is_inconclusive(monkeypatch, tmp_path):
    # Strict partner override pointing at a directory with no cf/verdict.py:
    # no fallback to the installed/legacy cf-gate, so the adapter fails closed.
    monkeypatch.setenv("PARTNER_CFGATE_ROOT", str(tmp_path / "no_cf_gate_here"))
    monkeypatch.delenv("CFGATE_ROOT", raising=False)
    monkeypatch.delenv("PARTNER_CFGATE_CONFIG", raising=False)
    monkeypatch.delenv("PARTNER_CFGATE_CLI", raising=False)
    adapter = cfgate.CFGateEvidenceAdapter()
    info = adapter.boundary_info()
    assert info["available"] is False
    assert info["rules_inlined"] is False
    assert info["adapter"] == "cf-gate"
    assert info["delegates_to"] == "cf.verdict.evaluate"
    assert "inconclusive" in info["reason"]

    result = adapter.evaluate({"claim_id": "c"}, {"A": {}, "B": {}, "C": {}})
    assert result["available"] is False
    assert result["delegated"] is False
    assert result["verdict"] == "inconclusive"
    assert "not computed by eval_platform" in result["reason"]
    assert result["effect"] == {}


def test_cf_gate_adapter_delegates_to_external_package(monkeypatch, tmp_path):
    """A fake cf-gate package proves eval_platform delegates instead of inlining rules."""
    fake_root = tmp_path / "fake_cf_gate"
    (fake_root / "cf").mkdir(parents=True)
    (fake_root / "cf" / "__init__.py").write_text("__version__ = '0.0.fake'\n", encoding="utf-8")
    (fake_root / "cf" / "verdict.py").write_text(
        "def evaluate(contract, arm_results):\n"
        "    return {'verdict': 'refuted', 'reason': 'fake external cf rule',\n"
        "            'effect': {'delta': -0.5}, 'dirty_arm': False, 'dirty_arms': {},\n"
        "            'checks': {'external': True}}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PARTNER_CFGATE_ROOT", str(fake_root))
    monkeypatch.delenv("CFGATE_ROOT", raising=False)
    monkeypatch.delenv("PARTNER_CFGATE_CONFIG", raising=False)
    monkeypatch.delenv("PARTNER_CFGATE_CLI", raising=False)
    for name in ("cf", "cf.verdict"):
        sys.modules.pop(name, None)
    try:
        adapter = cfgate.CFGateEvidenceAdapter()
        info = adapter.boundary_info()
        assert info["available"] is True
        assert info["rules_inlined"] is False
        assert info["cf_gate_source"] == "env:PARTNER_CFGATE_ROOT"
        result = adapter.evaluate({"claim_id": "c"}, {"A": {}, "B": {}, "C": {}})
        assert result["available"] is True
        assert result["delegated"] is True
        assert result["verdict"] == "refuted"
        assert result["reason"] == "fake external cf rule"
        assert result["checks"] == {"external": True}
        assert result["effect"] == {"delta": -0.5}
    finally:
        for name in ("cf", "cf.verdict"):
            sys.modules.pop(name, None)

    # Evidence built while cf-gate is unavailable records the boundary honestly.
    monkeypatch.setenv("PARTNER_CFGATE_ROOT", str(tmp_path / "no_cf_gate_here"))
    evidence = build_evidence(
        {"run_id": "r", "suite_id": "s", "summary": {"ok": True, "total": 1, "passed": 1,
                                                     "failed": 0, "pass_rate": 1.0}},
        {"verdict": GATE_PASS, "exit_code": EXIT_GATE_PASS},
    )
    assert evidence["cf_gate"]["available"] is False
    assert evidence["cf_gate"]["rules_inlined"] is False
    assert "rules_inlined" in evidence["cf_gate"]


def test_cfgate_module_contains_no_verdict_rule_implementation():
    """Boundary regression: the adapter shell must not inline cf-gate rules."""
    source = Path(cfgate.__file__).read_text(encoding="utf-8")
    # No direct import of the external `cf` package and no local verdict rules.
    assert "from cf import" not in source
    assert "import cf as" not in source
    assert "import cf.verdict" not in source
    assert "def evaluate_verdict" not in source
    assert "def evaluate(" in source  # adapter method only delegates
    assert "evaluate_verdict" in source
    assert "partner.evolution.cfgate_adapter" in source
    assert "resolve_cf_source" in source  # uses host diagnostics, never rules


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_run_gate_compare_replay_report_exit_codes(tmp_path, capsys):
    from partner.eval_platform.__main__ import main as eval_main

    ws = tmp_path / "cli_ws"
    assert eval_main(["-w", str(ws), "list", "--json"]) == 0
    suites = json.loads(capsys.readouterr().out)
    assert {s["suite_id"] for s in suites["suites"]} >= {"agent_contract", "data_safety"}

    evidence_out = tmp_path / "evidence.json"
    code = eval_main(["-w", str(ws), "run", "agent_contract", "--version", "1",
                      "--gate", "--evidence-out", str(evidence_out), "--json"])
    assert code == EXIT_GATE_PASS
    payload = json.loads(capsys.readouterr().out)
    assert payload["run"]["summary"]["ok"] is True
    assert payload["decision"]["verdict"] == GATE_PASS
    assert evidence_out.is_file()
    assert json.loads(evidence_out.read_text())["gate"]["verdict"] == GATE_PASS
    run_id = payload["run"]["run_id"]
    evidence_id = payload["evidence"]["evidence_id"]
    assert (ws / "state" / "eval_platform" / "evidence" / f"{evidence_id}.json").is_file()

    # Replay exit 0, report exit 0 (markdown written to file).
    assert eval_main(["-w", str(ws), "replay", "--run", run_id, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["matched"] is True
    out_md = tmp_path / "cli_report.md"
    assert eval_main(["-w", str(ws), "report", "--run", run_id, "--format", "md",
                      "--out", str(out_md)]) == 0
    capsys.readouterr()
    assert "agent_contract@1" in out_md.read_text()

    # Register a failing probe suite through the CLI and gate it: exit 1.
    probe_file = tmp_path / "probe_fail.json"
    probe_file.write_text(json.dumps(_probe_suite("cli_probe", 1, failing=True)), encoding="utf-8")
    assert eval_main(["-w", str(ws), "register", "--file", str(probe_file), "--json"]) == 0
    capsys.readouterr()
    assert eval_main(["-w", str(ws), "run", "cli_probe", "--gate", "--json"]) == EXIT_GATE_FAIL
    failed = json.loads(capsys.readouterr().out)
    assert failed["decision"]["verdict"] == GATE_FAIL
    assert failed["decision"]["exit_code"] == EXIT_GATE_FAIL

    # compare --suite --versions: built-in v1 -> v2 improved -> exit 0.
    assert eval_main(["-w", str(ws), "compare", "--suite", "agent_contract",
                      "--versions", "1,2", "--json"]) == 0
    cmp_payload = json.loads(capsys.readouterr().out)
    assert cmp_payload["comparison"]["verdict"] == "improved"
    base_run = cmp_payload["comparison"]["base"]["run_id"]
    cand_run = cmp_payload["comparison"]["candidate"]["run_id"]
    assert eval_main(["-w", str(ws), "compare", "--base", base_run, "--candidate", cand_run,
                      "--json"]) == 0
    capsys.readouterr()

    # Unknown run / suite -> exit 2.
    assert eval_main(["-w", str(ws), "gate", "--run", "run_missing", "--json"]) == 2
    capsys.readouterr()
    assert eval_main(["-w", str(ws), "run", "no_such_suite", "--json"]) == 2
    capsys.readouterr()
    assert eval_main(["-w", str(ws), "replay", "--run", "run_missing", "--json"]) == 2
    capsys.readouterr()
