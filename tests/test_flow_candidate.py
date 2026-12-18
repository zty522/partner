"""Governed flow candidates: schema/graph validation + isolated staging."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.evolution.flow_candidate import (FlowCandidateError,
                                              flow_candidate_files,
                                              stage_flow_candidate,
                                              validate_flow_candidate)

ROOT = Path(__file__).resolve().parents[1]
DEFS = ROOT / "partner/event_flows/definitions"


def _base_document(name: str = "research_brief", version: str = "1.2.0") -> dict:
    active = json.loads((DEFS / "index.json").read_text(encoding="utf-8"))["active"]
    current = json.loads((DEFS / f"{name}__{active[name]}.json").read_text(encoding="utf-8"))
    document = dict(current)
    document["version"] = version
    return document


def test_valid_bumped_flow_candidate_is_accepted():
    document = _base_document()
    result = validate_flow_candidate(ROOT, document)
    assert result["ok"] is True, result["problems"]
    assert result["name"] == "research_brief"
    assert result["base_version"] == "1.1.0"
    assert result["nodes"] > 0
    assert len(result["sha256"]) == 64
    assert "delivery.send_text" in result["events"]


def test_candidate_must_bump_version_and_keep_delivery():
    current = json.loads((DEFS / "research_brief__1.1.0.json").read_text(encoding="utf-8"))
    same = validate_flow_candidate(ROOT, dict(current))
    assert same["ok"] is False
    assert any("must be greater" in problem for problem in same["problems"])
    no_send = _base_document()
    no_send["nodes"] = [node for node in no_send["nodes"]
                        if node["event_type"] != "delivery.send_text"]
    missing = validate_flow_candidate(ROOT, no_send)
    assert missing["ok"] is False
    assert any("delivery.send_text" in problem for problem in missing["problems"])


def test_graph_cycle_unknown_event_and_duplicate_nodes_are_rejected():
    cycle = _base_document(version="1.2.1")
    for node in cycle["nodes"]:
        if node["node_id"] == "understand":
            node["depends_on"] = ["delivery_verify"]
    result = validate_flow_candidate(ROOT, cycle)
    assert result["ok"] is False
    assert any("graph" in problem.lower() or "cycle" in problem.lower()
               for problem in result["problems"])
    unknown = _base_document(version="1.2.2")
    unknown["nodes"][0]["event_type"] = "no.such_event"
    assert validate_flow_candidate(ROOT, unknown)["ok"] is False
    duplicate = _base_document(version="1.2.3")
    duplicate["nodes"][1]["node_id"] = duplicate["nodes"][0]["node_id"]
    assert validate_flow_candidate(ROOT, duplicate)["ok"] is False


def test_staging_writes_definition_index_preview_and_receipt(tmp_path):
    document = _base_document(version="1.2.4")
    receipt = stage_flow_candidate(ROOT, document, stage_dir=tmp_path / "stage")
    assert receipt["ok"] is True and receipt["status"] == "staged"
    assert (tmp_path / "stage" / "research_brief__1.2.4.json").is_file()
    index = json.loads((tmp_path / "stage/index.json").read_text(encoding="utf-8"))
    assert index["active"]["research_brief"] == "1.2.4"
    assert "research_brief__1.2.4.json" in index["files"]
    assert (tmp_path / "stage/receipt.json").is_file()
    assert receipt["document_sha256"] == receipt["validation"]["sha256"]


def test_candidate_files_do_not_touch_the_repo(tmp_path):
    document = _base_document(version="1.2.5")
    before = (DEFS / "index.json").read_text(encoding="utf-8")
    files = flow_candidate_files(ROOT, document)
    assert set(files) == {
        "partner/event_flows/definitions/research_brief__1.2.5.json",
        "partner/event_flows/definitions/index.json",
    }
    assert files["partner/event_flows/definitions/index.json"].count('"research_brief": "1.2.5"') == 1
    assert (DEFS / "index.json").read_text(encoding="utf-8") == before
    with pytest.raises(FlowCandidateError):
        flow_candidate_files(ROOT, {"name": "x", "version": "1.0.0", "nodes": []})


def _temp_repo(tmp_path: Path) -> Path:
    import shutil
    import subprocess

    repo = tmp_path / "repo"
    (repo / "partner/spec/schemas").mkdir(parents=True)
    shutil.copy2(ROOT / "partner/spec/schemas/flow.schema.json",
                 repo / "partner/spec/schemas/flow.schema.json")
    definitions = repo / "partner/event_flows/definitions"
    definitions.mkdir(parents=True)
    shutil.copy2(DEFS / "index.json", definitions / "index.json")
    shutil.copy2(DEFS / "research_brief__1.1.0.json", definitions / "research_brief__1.1.0.json")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "baseline"], cwd=repo, check=True)
    return repo


def _ok_bench(*args, **kwargs):
    return {"ok": True, "reason": "", "summary": {"pass_rate": 1.0}, "report": ""}


def _ok_check(root):
    return {"ok": True, "returncode": 0, "output": "flow definitions valid"}


def _ok_canary(*args, **kwargs):
    return {"ok": True, "decision": "promoted", "baseline_ok": True,
            "candidate_ok": True, "speedup_ratio": 0.1}


def test_flow_candidate_applies_and_keeps_commit(tmp_path):
    from partner.evolution.production_apply import apply_flow_candidate

    repo = _temp_repo(tmp_path)
    document = _base_document(version="1.2.0")
    receipt = apply_flow_candidate(
        str(tmp_path / "ws"), {"candidate_id": "cand_flow_ok", "artifact_type": "flow",
                               "flow_document": document},
        repo_root=repo, benchmark_runner=_ok_bench, flow_check_runner=_ok_check,
        canary_runner=_ok_canary)
    assert receipt["applied"] is True and receipt["production_effective"] is True
    assert receipt["flow"]["validation"]["ok"] is True
    assert receipt["benchmark"]["candidate"]["ok"] is True
    assert (repo / "partner/event_flows/definitions/research_brief__1.2.0.json").is_file()
    index = json.loads((repo / "partner/event_flows/definitions/index.json").read_text())
    assert index["active"]["research_brief"] == "1.2.0"
    log = __import__("subprocess").run(["git", "log", "--oneline", "-2"], cwd=repo,
                                       capture_output=True, text=True).stdout
    assert "evolution(flow-apply)" in log


def test_flow_candidate_rolls_back_when_flow_check_fails(tmp_path):
    from partner.evolution.production_apply import apply_flow_candidate

    repo = _temp_repo(tmp_path)
    document = _base_document(version="1.2.1")
    receipt = apply_flow_candidate(
        str(tmp_path / "ws"), {"candidate_id": "cand_flow_bad", "artifact_type": "flow",
                               "flow_document": document},
        repo_root=repo, benchmark_runner=_ok_bench, canary_runner=_ok_canary,
        flow_check_runner=lambda root: {"ok": False, "output": "index mismatch", "returncode": 1})
    assert receipt["applied"] is True and receipt["rolled_back"] is True
    assert receipt["production_effective"] is False
    assert "flow check failed" in receipt["reason"]
    index = json.loads((repo / "partner/event_flows/definitions/index.json").read_text())
    assert index["active"]["research_brief"] == "1.1.0"
    assert not (repo / "partner/event_flows/definitions/research_brief__1.2.1.json").exists()


def test_flow_candidate_rejects_invalid_document_before_apply(tmp_path):
    from partner.evolution.production_apply import apply_flow_candidate

    repo = _temp_repo(tmp_path)
    bad = _base_document(version="1.2.2")
    bad["nodes"] = []
    receipt = apply_flow_candidate(
        str(tmp_path / "ws"), {"candidate_id": "cand_flow_invalid", "artifact_type": "flow",
                               "flow_document": bad},
        repo_root=repo, benchmark_runner=_ok_bench, flow_check_runner=_ok_check,
        canary_runner=_ok_canary)
    assert receipt["applied"] is False
    assert "flow validation failed" in receipt["reason"]
    assert json.loads((repo / "partner/event_flows/definitions/index.json").read_text())[
        "active"]["research_brief"] == "1.1.0"


def test_lab_candidate_from_flow_definition_has_flow_artifact():
    from partner.evolution.lab import _candidate_from_args

    document = _base_document(version="1.2.6")
    candidate = _candidate_from_args(
        reason="flow candidate test", hypothesis="research_brief critic latency",
        target_files=[], improvement_focus="latency", rollback="revert flow",
        risk="low", flow_definition=document)
    assert candidate["artifact_type"] == "flow"
    assert candidate["flow_document"]["version"] == "1.2.6"
    assert candidate["target_files"][0].startswith("partner/event_flows/definitions/")
    assert candidate["candidate_id"].startswith("cand_flow_")


def _flow_candidate_payload(document: dict, candidate_id: str = "cand_flow_1") -> dict:
    return {
        "candidate_id": candidate_id,
        "artifact_type": "flow",
        "flow_document": document,
        "target_files": [f"partner/event_flows/definitions/{document['name']}__{document['version']}.json",
                         "partner/event_flows/definitions/index.json"],
        "causal_hypothesis": "bounded research flow can be tuned via data",
        "success_criteria": ["flow validates", "benchmark gate passes"],
        "change": "flow candidate",
    }


def test_flow_candidate_isolate_validates_stages_and_registers(tmp_path):
    from types import SimpleNamespace

    from partner.events.improvement.self_evolution import candidate_isolate
    from partner.governance.candidate_execution import load_candidate

    document = _base_document(version="1.2.0")
    candidate = _flow_candidate_payload(document)
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_flow", request="r")
    params = {
        "intent_contract": {"allowed_instances": ["01"], "evidence_refs": ["job_failed: boom"]},
        "flow_outputs": {
            "observe": {"issue": {"issue_id": "issue_flow"}},
            "candidate": {"semantic_output": dict(candidate)},
            "critic": {"semantic_output": {"accepted": True}},
        },
    }
    value = candidate_isolate(ctx, params)
    assert value.get("candidate_registration_error") is None, value.get("candidate_registration_error")
    assert value["flow_validation"]["ok"] is True, value["flow_validation"]["problems"]
    assert value["isolation"]["kind"] == "flow_candidate"
    assert Path(value["isolation"]["stage_dir"]).is_dir()
    registered = load_candidate(str(tmp_path), "cand_flow_1")
    assert registered is not None
    assert registered["artifact_type"] == "flow"
    assert registered["execution_contract"]["kind"] == "flow"
    assert registered["execution_contract"]["flow_experiment"] == value["isolation"]["experiment_id"]


def test_flow_candidate_isolate_rejects_same_version(tmp_path):
    from types import SimpleNamespace

    from partner.events.improvement.self_evolution import candidate_isolate
    from partner.governance.candidate_execution import load_candidate

    document = _base_document(version="1.1.0")  # same as active
    candidate = _flow_candidate_payload(document, candidate_id="cand_flow_bad")
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_flow_bad", request="r")
    params = {"intent_contract": {"allowed_instances": ["01"]},
              "flow_outputs": {"observe": {"issue": {"issue_id": "issue_flow"}},
                               "candidate": {"semantic_output": dict(candidate)}}}
    value = candidate_isolate(ctx, params)
    assert value["flow_validation"]["ok"] is False
    assert "isolation" not in value
    assert load_candidate(str(tmp_path), "cand_flow_bad") is None


def test_flow_candidate_compare_promotes_validation(tmp_path):
    from types import SimpleNamespace

    from partner.events.improvement.self_evolution import matched_compare

    document = _base_document(version="1.2.0")
    validation = validate_flow_candidate(ROOT, document)
    isolation = {"experiment_id": "experiment_flow_x", "stage_dir": str(tmp_path / "stage"),
                 "manifest_path": str(tmp_path / "stage/receipt.json")}
    params = {"flow_outputs": {"isolate": {"flow_validation": validation,
                                           "isolation": isolation}}}
    out = matched_compare(SimpleNamespace(workspace=str(tmp_path), job_id="job_flow_cmp",
                                          request="r", flow_id="flow_flow_cmp"), params)
    comparison = out["semantic_output"]
    assert comparison["decision"] == "promoted"
    assert comparison["improved"] is True
    assert comparison["regression_passed"] is True
    assert comparison["evidence_refs"]


def test_partner_flows_dir_env_override_selects_canary_definitions(tmp_path, monkeypatch):
    import shutil

    from partner.event_flows.loader import definitions_dir, load_flow_definitions

    candidate_dir = tmp_path / "definitions"
    candidate_dir.mkdir()
    shutil.copy2(DEFS / "research_brief__1.0.0.json",
                 candidate_dir / "research_brief__1.0.0.json")
    (candidate_dir / "index.json").write_text(json.dumps({
        "schema_version": 1,
        "active": {"research_brief": "1.0.0"},
        "files": ["research_brief__1.0.0.json"],
    }), encoding="utf-8")
    monkeypatch.setenv("PARTNER_FLOWS_DIR", str(candidate_dir))
    assert definitions_dir() == candidate_dir.resolve()
    active, versions = load_flow_definitions()
    assert set(active) == {"research_brief"}
    monkeypatch.delenv("PARTNER_FLOWS_DIR")
    assert "research_brief" in load_flow_definitions()[0]


def test_flow_candidate_canary_gate_rejects_before_apply(tmp_path):
    from partner.evolution.production_apply import apply_flow_candidate

    repo = _temp_repo(tmp_path)
    document = _base_document(version="1.2.3")
    def _bad_canary(*args, **kwargs):
        return {"ok": False, "decision": "inconclusive",
                "baseline_ok": True, "candidate_ok": False,
                "baseline": {"ok": True}, "candidate_run": {"ok": False}}
    receipt = apply_flow_candidate(
        str(tmp_path / "ws"), {"candidate_id": "cand_flow_canary_bad",
                               "artifact_type": "flow", "flow_document": document},
        repo_root=repo, benchmark_runner=_ok_bench, flow_check_runner=_ok_check,
        canary_runner=_bad_canary)
    assert receipt["applied"] is False
    assert "behavioural canary" in receipt["reason"]
    assert json.loads((repo / "partner/event_flows/definitions/index.json").read_text())[
        "active"]["research_brief"] == "1.1.0"


def test_canary_compares_baseline_and_candidate_and_writes_receipt(tmp_path):
    from partner.evolution.flow_canary import evaluate_flow_candidate

    document = _base_document(version="1.2.0")
    calls = []

    def runner(repo, scenario, *, workspace, flows_dir=None, timeout_seconds=600):
        calls.append({"flows_dir": flows_dir, "workspace": str(workspace)})
        return {"ok": True, "status": "done", "seconds": 40.0 if flows_dir else 50.0,
                "flow_type": "research_brief"}

    receipt = evaluate_flow_candidate(
        ROOT, document, scenario_id="research_brief_papers",
        workspace_root=tmp_path, runner=runner)
    assert receipt["ok"] is True
    assert receipt["decision"] == "promoted"
    assert receipt["speedup_ratio"] == 0.2
    assert len(calls) == 2
    assert calls[0]["flows_dir"] is None
    assert calls[1]["flows_dir"]
    assert (tmp_path / "state/evolution/canary").is_dir()
    saved = list((tmp_path / "state/evolution/canary").glob("*/canary.json"))
    assert saved and json.loads(saved[0].read_text())["scenario"] == "research_brief_papers"


def test_canary_rejects_invalid_candidate_without_running(tmp_path):
    from partner.evolution.flow_canary import evaluate_flow_candidate

    bad = _base_document(version="1.1.0")  # same version: invalid
    calls = []
    receipt = evaluate_flow_candidate(
        ROOT, bad, workspace_root=tmp_path,
        runner=lambda *a, **k: calls.append(1) or {"ok": True, "seconds": 1.0})
    assert receipt["ok"] is False and receipt["decision"] == "rejected"
    assert calls == []
    assert receipt["validation"]["ok"] is False


def test_flow_canary_promotion_gate_fails_closed():
    from partner.events.improvement.self_evolution import flow_canary_gate

    requested, reason, summary = flow_canary_gate("promoted", None)
    assert requested == "inconclusive"
    assert "canary" in reason and summary["ok"] is False
    requested, reason, summary = flow_canary_gate("promoted", {
        "ok": True, "decision": "inconclusive", "baseline_seconds": 10,
        "candidate_seconds": 11, "scenario_ids": ["a"]})
    assert requested == "inconclusive" and "未通过" in reason
    assert summary["speedup_ratio"] is None
    ok_report = {"ok": True, "decision": "promoted", "baseline_seconds": 100,
                 "candidate_seconds": 80, "speedup_ratio": 0.2,
                 "scenario_ids": ["a", "b"], "evidence_refs": ["/tmp/x.json"]}
    requested, reason, summary = flow_canary_gate("promoted", ok_report)
    assert requested == "promoted" and reason == ""
    assert summary["scenario_ids"] == ["a", "b"] and summary["ok"] is True
    # non-promoted requests are untouched
    assert flow_canary_gate("rejected", None) == ("rejected", "", {})


def test_flow_isolate_canary_execute_attaches_report(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from partner.events.improvement import self_evolution
    from partner.events.improvement.self_evolution import candidate_isolate

    document = _base_document(version="1.2.7")
    candidate = _flow_candidate_payload(document, candidate_id="cand_flow_canary_auto")
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_flow_auto", request="r")
    params = {"intent_contract": {"allowed_instances": ["01"],
                                  "flow_canary_execute": True,
                                  "evidence_refs": ["job_failed: boom"]},
              "flow_outputs": {"observe": {"issue": {"issue_id": "issue_flow"}},
                               "candidate": {"semantic_output": dict(candidate)}}}
    monkeypatch.setattr(
        "partner.evolution.flow_canary.evaluate_flow_candidate",
        lambda *a, **k: {"ok": True, "decision": "promoted", "baseline_seconds": 10,
                         "candidate_seconds": 9, "scenario_ids": ["a"]})
    value = candidate_isolate(ctx, params)
    assert value.get("flow_canary_error") is None, value.get("flow_canary_error")
    assert value["flow_canary"]["decision"] == "promoted"


def test_canary_scenarios_cover_quick_action_and_flow_assertions():
    from partner.evolution.flow_canary import list_scenarios, load_scenario

    ids = list_scenarios()
    for scenario_id in ("quick_action_listing", "quick_action_config", "quick_action_quality",
                        "research_brief_papers", "research_brief_missing",
                        "research_brief_conflict", "research_brief_user_need"):
        assert scenario_id in ids, scenario_id
    for scenario_id in ("research_brief_conflict", "research_brief_user_need"):
        scenario = load_scenario(scenario_id)
        assert scenario["expect"]["quality"], scenario_id
        assert scenario["expect"]["files_content"], scenario_id
    quick = load_scenario("quick_action_listing")
    assert quick["flow"] == "quick_action"
    assert quick["expect"]["files"] == ["submission.json"]
    assert "alpha.txt" in quick["expect"]["message_contains"]


def _ab_runner(quick_ok=True, project_ok=True, quick_s=10.0, project_s=20.0):
    calls = []

    def runner(repo, scenario, *, workspace, flows_dir=None, extra_env=None,
               expected_flow=None, timeout_seconds=600):
        calls.append(dict(extra_env or {}))
        flow = str((extra_env or {}).get("PARTNER_CANARY_FORCE_FLOW") or "")
        if flow == "quick_action":
            return {"ok": quick_ok, "status": "done", "seconds": quick_s,
                    "flow_type": expected_flow or flow}
        return {"ok": project_ok, "status": "done", "seconds": project_s,
                "flow_type": expected_flow or flow}

    return runner, calls


def test_ab_canary_keeps_quick_when_it_is_faster(tmp_path):
    from partner.evolution.flow_canary import evaluate_flow_ab

    runner, calls = _ab_runner(quick_s=10.0, project_s=20.0)
    receipt = evaluate_flow_ab(ROOT, "quick_action_listing",
                               flow_a="quick_action", flow_b="project_iteration",
                               workspace_root=tmp_path, runner=runner)
    assert receipt["recommendation"] == "retain_flow_a"
    assert receipt["a_ok"] is True and receipt["b_ok"] is True
    assert receipt["speedup_b_vs_a"] == -1.0
    assert calls[0]["PARTNER_CANARY_FORCE_FLOW"] == "quick_action"
    assert calls[0]["PARTNER_CANARY_FORCE_PROFILE"] == "quick"
    assert calls[1]["PARTNER_CANARY_FORCE_FLOW"] == "project_iteration"
    assert calls[1]["PARTNER_CANARY_FORCE_PROFILE"] == "deep"


def test_ab_canary_retires_quick_when_project_is_faster_or_quick_fails(tmp_path):
    from partner.evolution.flow_canary import evaluate_flow_ab

    runner, _ = _ab_runner(quick_s=30.0, project_s=20.0)
    receipt = evaluate_flow_ab(ROOT, "quick_action_listing",
                               flow_a="quick_action", flow_b="project_iteration",
                               workspace_root=tmp_path, runner=runner)
    assert receipt["recommendation"] == "retire_flow_a"
    assert "no slower" in receipt["reason"]

    runner2, _ = _ab_runner(quick_ok=False, project_ok=True, quick_s=5.0, project_s=20.0)
    receipt2 = evaluate_flow_ab(ROOT, "quick_action_listing",
                                flow_a="quick_action", flow_b="project_iteration",
                                workspace_root=tmp_path, runner=runner2)
    assert receipt2["recommendation"] == "retire_flow_a"
    assert "flow_a failed" in receipt2["reason"]

    runner3, _ = _ab_runner(quick_ok=True, project_ok=False)
    receipt3 = evaluate_flow_ab(ROOT, "quick_action_listing",
                                flow_a="quick_action", flow_b="project_iteration",
                                workspace_root=tmp_path, runner=runner3)
    assert receipt3["recommendation"] == "retain_flow_a"
    assert "flow_b failed" in receipt3["reason"]


def test_canary_quality_rubric_checks(tmp_path):
    from partner.evolution.flow_canary import _evaluate_quality

    ok = _evaluate_quality(tmp_path, "这是包含 38% 和 41% 的完整回答。",
                           {"quality": {"min_message_chars": 10,
                                        "forbidden_message_substrings": ["模拟"]}})
    assert ok["ok"] is True and ok["score"] == 1.0
    short = _evaluate_quality(tmp_path, "短", {"quality": {"min_message_chars": 100}})
    assert short["ok"] is False and short["score"] == 0.0
    forbidden = _evaluate_quality(tmp_path, "这里包含模拟数据", {
        "quality": {"forbidden_message_substrings": ["模拟"]}})
    assert forbidden["ok"] is False
    links = _evaluate_quality(tmp_path, "见 [来源](https://example.org/a)", {
        "quality": {"require_links": 1}})
    assert links["ok"] is True
    missing_links = _evaluate_quality(tmp_path, "没有链接", {"quality": {"require_links": 2}})
    assert missing_links["ok"] is False
    # no quality requirements => quality passes with full score
    empty = _evaluate_quality(tmp_path, "任意", {})
    assert empty["ok"] is True and empty["score"] == 1.0


def test_ab_canary_multi_scenario_rejects_quality_regression(tmp_path):
    from partner.evolution.flow_canary import evaluate_flow_ab

    def runner(repo, scenario, *, workspace, flows_dir=None, extra_env=None,
               expected_flow=None, timeout_seconds=600):
        flow = str((extra_env or {}).get("PARTNER_CANARY_FORCE_FLOW") or "")
        if flow == "quick_action":
            return {"ok": True, "status": "done", "seconds": 10.0,
                    "quality": {"ok": True, "score": 1.0}}
        # project_iteration is faster but quality regresses
        return {"ok": True, "status": "done", "seconds": 5.0,
                "quality": {"ok": True, "score": 0.5}}

    receipt = evaluate_flow_ab(
        ROOT, "quick_action_listing", flow_a="quick_action", flow_b="project_iteration",
        scenario_ids=["quick_action_listing", "quick_action_quality"],
        workspace_root=tmp_path, runner=runner)
    assert receipt["recommendation"] == "retain_flow_a"
    assert receipt["quality_regressed"] is True
    assert len(receipt["scenarios"]) == 2
    assert "quality regressed" in receipt["reason"]


def test_flow_compare_uses_canary_evidence(tmp_path):
    from types import SimpleNamespace

    from partner.events.improvement.self_evolution import _compare_flow_candidate
    from partner.evolution.flow_candidate import validate_flow_candidate

    document = _base_document(version="1.2.8")
    validation = validate_flow_candidate(ROOT, document)
    assert validation["ok"] is True

    def run(canary):
        comparison = _compare_flow_candidate(
            SimpleNamespace(workspace=str(tmp_path)), {}, validation,
            {"isolation": {"stage_dir": str(tmp_path / "stage")},
             "flow_canary": canary})
        return comparison

    rejected = run({"ok": False, "decision": "rejected", "baseline_seconds": 10,
                    "candidate_seconds": 20, "scenario_ids": ["a"],
                    "evidence_refs": ["/tmp/canary.json"]})
    assert rejected["decision"] == "rejected"
    assert rejected["criteria_results"]["flow_canary"]["decision"] == "rejected"
    assert rejected["regression_passed"] is False

    promoted = run({"ok": True, "decision": "promoted", "baseline_seconds": 20,
                    "candidate_seconds": 10, "speedup_ratio": 0.5,
                    "scenario_ids": ["a"], "evidence_refs": ["/tmp/canary.json"]})
    assert promoted["decision"] == "promoted"
    assert promoted["regression_passed"] is True
    assert promoted["criteria_results"]["flow_canary"]["ok"] is True


def test_canary_multi_attempt_requires_stable_median_not_best(tmp_path):
    from partner.evolution.flow_canary import evaluate_flow_candidate

    outcomes = [
        {"ok": True, "status": "done", "seconds": 100.0},  # baseline
        {"ok": True, "status": "done", "seconds": 10.0},   # candidate best
        {"ok": True, "status": "done", "seconds": 200.0},  # candidate median is slower
    ]
    calls = []

    def runner(repo, scenario, **kwargs):
        calls.append(kwargs.get("flows_dir"))
        return dict(outcomes[len(calls) - 1])

    receipt = evaluate_flow_candidate(
        ROOT, _base_document(version="1.2.9"), scenario_ids=["research_brief_papers"],
        workspace_root=tmp_path, attempts=2, runner=runner)
    assert receipt["decision"] == "inconclusive"
    assert receipt["stability"]["stable_gate"] == "median+ok_rate"
    assert receipt["stability"]["stable_speed"] is False
    assert receipt["stability"]["candidate_seconds_median"] == 105.0


def test_canary_tolerates_missing_scenario_workspace(tmp_path, monkeypatch):
    """Clean clones (GitHub CI) may lack the gitignored scenario workspace."""
    import json

    from partner.evolution import flow_canary

    scenarios = tmp_path / "scenarios"
    scen = scenarios / "bare_scenario"
    scen.mkdir(parents=True)
    (scen / "scenario.json").write_text(json.dumps({
        "flow": "quick_action", "prompt": "list files",
        "workspace": "workspace", "expect": {},
    }), encoding="utf-8")
    monkeypatch.setattr(flow_canary, "SCENARIOS_DIR", scenarios)
    seen = []

    def runner(repo, scenario, *, workspace, flows_dir=None, extra_env=None,
               expected_flow=None, timeout_seconds=600):
        seen.append(Path(workspace).is_dir())
        return {"ok": True, "status": "done", "seconds": 1.0,
                "flow_type": expected_flow or "", "quality": {"ok": True, "score": 1.0}}

    receipt = flow_canary.evaluate_flow_ab(
        ROOT, "bare_scenario", flow_a="quick_action", flow_b="project_iteration",
        scenario_ids=["bare_scenario"], workspace_root=tmp_path, runner=runner)
    assert seen == [True, True]
    assert receipt["scenarios"][0]["scenario"] == "bare_scenario"
