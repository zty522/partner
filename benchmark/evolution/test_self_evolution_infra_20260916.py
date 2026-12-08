"""v2 self-evolution infrastructure tests."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# 1. release_compare uses junitxml (not regex)

def test_release_compare_uses_junitxml_not_regex():
    from partner.runtime.evolution_experiment import release_compare
    base = {
        "kind":"baseline","exit_code":0,"timed_out":False,"cases":[
            {"class":"benchmark/test_a.py","name":"test_x","failed":False,"error":False,"skipped":False},
            {"class":"benchmark/test_a.py","name":"test_y","failed":True,"error":False,"skipped":False},
        ],
        "failed_total":1,"collected":2,
    }
    cand = {
        "kind":"candidate","exit_code":0,"timed_out":False,"cases":[
            {"class":"benchmark/test_a.py","name":"test_x","failed":False,"error":False,"skipped":False},
        ],
        "failed_total":0,"collected":1,
    }
    diff = release_compare(base, cand, {})
    assert "benchmark/test_a.py::test_y" in diff["missing_in_candidate"], diff
    assert diff["decision"] == "rejected_test_disappeared", diff


def test_release_compare_recovered_passes():
    from partner.runtime.evolution_experiment import release_compare
    base = {
        "kind":"baseline","exit_code":1,"timed_out":False,"cases":[
            {"class":"a.py","name":"x","failed":True,"error":False,"skipped":False},
            {"class":"a.py","name":"y","failed":False,"error":False,"skipped":False},
        ],
        "failed_total":1,"collected":2,
    }
    cand = {
        "kind":"candidate","exit_code":0,"timed_out":False,"cases":[
            {"class":"a.py","name":"x","failed":False,"error":False,"skipped":False},
            {"class":"a.py","name":"y","failed":False,"error":False,"skipped":False},
        ],
        "failed_total":0,"collected":2,
    }
    diff = release_compare(base, cand, {})
    assert diff["new_failures"] == [], diff
    assert "a.py::x" in diff["recovered"], diff
    assert diff["decision"] in ("validated_promote","validated_with_baseline_failures"), diff


def test_release_compare_new_failure_blocked():
    from partner.runtime.evolution_experiment import release_compare
    base = {
        "kind":"baseline","exit_code":0,"timed_out":False,"cases":[
            {"class":"a.py","name":"x","failed":False,"error":False,"skipped":False},
        ],
        "failed_total":0,"collected":1,
    }
    cand = {
        "kind":"candidate","exit_code":1,"timed_out":False,"cases":[
            {"class":"a.py","name":"x","failed":True,"error":False,"skipped":False},
        ],
        "failed_total":1,"collected":1,
    }
    diff = release_compare(base, cand, {})
    assert diff["new_failures"] == ["a.py::x"], diff
    assert diff["decision"] == "rejected_new_regression", diff


def test_release_compare_invalid_when_no_cases():
    from partner.runtime.evolution_experiment import release_compare
    diff = release_compare({"cases":[],"timed_out":False}, {"cases":[],"timed_out":False}, {})
    assert diff["decision"] == "invalid", diff


def test_release_compare_invalid_when_timeout():
    from partner.runtime.evolution_experiment import release_compare
    diff = release_compare({"cases":[{"class":"a","name":"b","failed":False}],"timed_out":True},
                           {"cases":[{"class":"a","name":"b","failed":False}],"timed_out":False}, {})
    assert diff["decision"] == "invalid", diff


# 2. apply then rollback is idempotent

def test_apply_and_rollback_restores_original_hash(monkeypatch):
    from partner.runtime import evolution_experiment as ee_mod
    tmp = Path(tempfile.mkdtemp())
    src_file = tmp / "partner" / "events" / "cycle.py"
    src_file.parent.mkdir(parents=True, exist_ok=True)
    original = b"ORIGINAL_BODY"
    src_file.write_bytes(original)
    monkeypatch.setattr(ee_mod, "REPO", tmp)

    iso_dir = tmp / "isolated"
    iso_dir.mkdir()
    cand_repo = iso_dir / "candidate"
    (cand_repo / "partner" / "events").mkdir(parents=True)
    (cand_repo / "partner" / "events" / "cycle.py").write_bytes(b"PATCHED_BODY")

    isolated = {"directory":str(iso_dir),"target_files":["partner/events/cycle.py"],"ready":True}
    frozen = {"source_hashes":{"partner/events/cycle.py":ee_mod.sha(ee_mod.safe_source("partner/events/cycle.py"))}}

    directory = tmp / "state" / "cycles" / "job_x" / "evolution"
    directory.mkdir(parents=True, exist_ok=True)

    applied = ee_mod.apply_source(directory, isolated, frozen, ["partner/events/cycle.py"], authorized=True)
    assert applied["status"] == "applied", applied
    assert ee_mod.sha(ee_mod.safe_source("partner/events/cycle.py")) != frozen["source_hashes"]["partner/events/cycle.py"]
    assert (directory / "apply.json").exists()

    applied2 = ee_mod.apply_source(directory, isolated, frozen, ["partner/events/cycle.py"], authorized=True)
    assert applied2 == applied

    rolled = ee_mod.rollback_source(directory, applied)
    assert rolled["status"] == "rolled_back", rolled
    assert ee_mod.sha(ee_mod.safe_source("partner/events/cycle.py")) == frozen["source_hashes"]["partner/events/cycle.py"]
    assert (directory / "rollback.json").exists()


# 3. failure_analyze classifies buckets

def test_failure_analyze_classifies_new_regression():
    import types
    import partner.events.autonomous_evolution as aev
    orig_saved = aev.saved
    fake_state = {
        "release_compare":{"decision":"rejected_new_regression","new_failures":["x::y"]},
        "apply_source":{"status":"applied"},
        "decision":{"decision":"rejected"},
    }
    aev.saved = lambda ctx, name: fake_state.get(name, {})
    try:
        ctx = types.SimpleNamespace(workspace="/tmp", job_id="j", instance_id="02")
        result = aev.failure_analyze_handler(ctx, {"cause":"release_failed","node_id":"failure_analyze"})
        so = result["semantic_output"]
        assert so["bucket"] == "candidate_regression", result
        assert so["action"] == "candidate_revision", result
    finally:
        aev.saved = orig_saved


def test_failure_analyze_classifies_test_disappeared():
    import types
    import partner.events.autonomous_evolution as aev
    orig_saved = aev.saved
    fake_state = {
        "release_compare":{"decision":"rejected_test_disappeared"},
        "apply_source":{"status":"applied"},
        "decision":{"decision":"rejected"},
    }
    aev.saved = lambda ctx, name: fake_state.get(name, {})
    try:
        ctx = types.SimpleNamespace(workspace="/tmp", job_id="j", instance_id="02")
        result = aev.failure_analyze_handler(ctx, {"node_id":"failure_analyze"})
        so = result["semantic_output"]
        assert so["bucket"] == "test_contract_broken", result
        assert so["action"] == "tests_repair", result
    finally:
        aev.saved = orig_saved


def test_failure_analyze_classifies_no_candidate_qualified():
    import types
    import partner.events.autonomous_evolution as aev
    orig_saved = aev.saved
    fake_state = {
        "release_compare":{"decision":"invalid"},
        "apply_source":{"status":"applied"},
        "decision":{"decision":"inconclusive"},
    }
    aev.saved = lambda ctx, name: fake_state.get(name, {})
    try:
        ctx = types.SimpleNamespace(workspace="/tmp", job_id="j", instance_id="02")
        result = aev.failure_analyze_handler(ctx, {"node_id":"failure_analyze"})
        so = result["semantic_output"]
        assert so["bucket"] == "no_candidate_qualified", result
        assert so["action"] == "candidate_revision", result
    finally:
        aev.saved = orig_saved


# 4. tests_preflight handler returns structured result

def test_tests_preflight_returns_structured_shape(monkeypatch, tmp_path):
    """Stub the executor and assert the result wrapper has the v2 shape."""
    import types
    import partner.events.autonomous_evolution as aev
    fake_plan = {"tests":["benchmark/test_demo.py::test_x"], "regression_tests":[],
                 "expectations":[{"test_name":"test_x","kind":"repair"}]}
    import partner.runtime.evolution_experiment as ee
    monkeypatch.setattr(ee, "freeze", lambda d, plan, expectations: {
        "repo":str(tmp_path),"tests":plan["tests"],
        "regression_tests":plan["regression_tests"],"test_sha256":"abc"})
    monkeypatch.setattr(ee, "REPO", tmp_path)
    fake_state = {"tests":fake_plan}
    orig_saved = aev.saved
    orig_directory = aev.directory
    aev.saved = lambda ctx, name: fake_state.get(name, {})
    aev.directory = lambda ctx: tmp_path
    try:
        class FakeRun:
            returncode = 0
            stdout = b""
        import subprocess as sp
        monkeypatch.setattr(sp, "run", lambda *a, **k: FakeRun())
        ctx = types.SimpleNamespace(workspace=str(tmp_path), job_id="j", instance_id="02")
        result = aev.tests_preflight(ctx, {"node_id":"tests_preflight"})
        so = result["semantic_output"]
        assert "executed" in so
        assert "kind_classifications" in so
        assert "summary" in so
        for kind in ("target_failure","no_import","timeout","ok","skipped"):
            assert kind in so["summary"]
    finally:
        aev.saved = orig_saved
        aev.directory = orig_directory


# 5. activate rejects when live source changed (rebase_required)

def test_activate_rejects_when_live_source_changed(monkeypatch):
    from partner.runtime import evolution_experiment as ee_mod
    tmp = Path(tempfile.mkdtemp())
    src = tmp / "partner" / "events" / "cycle.py"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("a = 1")
    monkeypatch.setattr(ee_mod, "REPO", tmp)
    iso = tmp / "isolated"
    iso.mkdir()
    (iso / "candidate").mkdir()
    (iso / "candidate" / "partner" / "events").mkdir(parents=True)
    (iso / "candidate" / "partner" / "events" / "cycle.py").write_text("a = 2")
    isolated = {"directory":str(iso),"target_files":["partner/events/cycle.py"],"ready":True}
    wrong_frozen_hash = "0"*64
    frozen = {"source_hashes":{"partner/events/cycle.py":wrong_frozen_hash},
              "test_hashes":{},"repo":str(iso/"candidate"),
              "tests":[],"regression_tests":[]}
    directory = tmp / "cyc"
    directory.mkdir()
    value = ee_mod.activate(directory, isolated, frozen, ["partner/events/cycle.py"], authorized=True)
    assert value["status"] == "rebase_required", value
    assert value["production_effective"] is False


# 6. runtime_verify loads each target

def test_runtime_verify_records_result_per_target(tmp_path):
    """perform_runtime_verify attempts to import each target module and records
    the result without crashing on transient failures."""
    from partner.runtime import evolution_experiment as ee_mod
    applied = {"files":["partner/events/cycle.py"],
               "before":{"partner/events/cycle.py":"x"},
               "after":{"partner/events/cycle.py":"y"}}
    verify = ee_mod.perform_runtime_verify(tmp_path, applied)
    assert isinstance(verify["results"], list)
    assert len(verify["results"]) >= 1


# 7. request_runtime_reload writes a marker file

def test_request_runtime_reload_writes_scheduler_marker(tmp_path):
    from partner.runtime import evolution_experiment as ee_mod
    rec = ee_mod.request_runtime_reload(tmp_path, ["partner/events/cycle.py"])
    assert rec["action"] == "reload_workers"
    marker = tmp_path / "state" / "instance_scheduler.json"
    assert marker.exists()


# 8. current dynamic flow is registered; v2 remains version-addressable

def test_autonomous_evolution_v2_registered():
    from partner.event_flows import build_flow_registry
    registry = build_flow_registry()
    flow = registry.get("autonomous_evolution")
    assert flow.version == "3.5.0", flow.version
    node_ids = [n.node_id for n in flow.nodes]
    for required in (
        "collect","read_plan","sources","audit","counter",
        "supervise_synthesize","supervise_expectations_update","route_plan",
        "route_dispatch","issue_select","design","design_confirm","target_consistency",
        "tests","tests_preflight","tests_review","test_repair_v2","tests_review_2","freeze",
        "attempt_loop",
        "decision","release_baseline","release_candidate","release_compare",
        "failure_analyze","apply_source","runtime_reload","benchmark_gate","runtime_verify",
        "rollback","rollback_verify","record","engine_continue",
    ):
        assert required in node_ids, f"missing {required} in v3.4 flow"
    assert registry.get('autonomous_evolution', version='2.0.0').version == '2.0.0'
    assert registry.get('autonomous_evolution', version='3.0.0').node('tests').depends_on == ('design_confirm',)
    assert registry.get('autonomous_evolution', version='3.1.0').version == '3.1.0'
    assert registry.get('autonomous_evolution', version='3.2.0').version == '3.2.0'
    assert registry.get('autonomous_evolution', version='3.3.0').node('design').depends_on == ('counter', 'issue_select')
    assert registry.get('autonomous_evolution', version='3.3.0').node('record').depends_on[0] != 'engine_continue'
    assert registry.get('autonomous_evolution', version='3.4.0').node('engine_continue').depends_on == ('record',)
    assert registry.get('supervision_cycle').version == '1.0.0'


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
