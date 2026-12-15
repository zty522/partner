"""D3: frozen snapshots include tests; missing inputs are structured; real replay works."""
from __future__ import annotations

from pathlib import Path

from partner.runtime import evolution_experiment, matched_execution


def test_freeze_snapshot_includes_tests_for_held_out(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "partner").mkdir(parents=True)
    (repo / "partner/__init__.py").write_text("", encoding="utf-8")
    (repo / "benchmark").mkdir()
    (repo / "benchmark/test_reg.py").write_text("def test_reg():\n    assert True\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests/test_frozen_contracts.py").write_text(
        "def test_contract():\n    assert True\n", encoding="utf-8")
    monkeypatch.setattr(evolution_experiment, "REPO", repo)
    directory = tmp_path / "exp"
    test_code = "def test_effect():\n    assert True\n"
    frozen = evolution_experiment.freeze(directory, {
        "test_code": test_code, "reproducer_names": ["test_effect"],
        "regression_tests": ["benchmark/test_reg.py"], "held_out_tests": ["tests/test_frozen_contracts.py"],
    }, [{"test_name": "test_effect", "kind": "repair"}])
    snapshot = Path(frozen["repo"])
    assert (snapshot / "tests/test_frozen_contracts.py").is_file()
    assert (snapshot / "benchmark/test_reg.py").is_file()


def test_missing_held_out_file_returns_structured_error(tmp_path):
    repo = tmp_path / "repo"
    (repo / "partner").mkdir(parents=True)
    (repo / "partner/mod.py").write_text("def value():\n    return 1\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests/test_target.py").write_text(
        "from partner.mod import value\n\ndef test_value():\n    assert value() == 2\n", encoding="utf-8")
    (repo / "tests/test_reg.py").write_text("def test_reg():\n    assert True\n", encoding="utf-8")
    patch = ("--- a/partner/mod.py\n+++ b/partner/mod.py\n@@ -1,2 +1,2 @@\n"
             " def value():\n-    return 1\n+    return 2\n")
    result = matched_execution.isolate(tmp_path / "ws", {
        "unified_diff": patch,
        "reproducer_tests": ["tests/test_target.py::test_value"],
        "regression_tests": ["tests/test_reg.py::test_reg"],
        "held_out_tests": ["tests/test_missing.py::test_held"],
        "expectations": [{"test_name": "test_value", "kind": "repair"}],
    }, repo=repo)
    assert result["ok"] is False and result["ready"] is False
    assert result["error"]["code"] == "missing_test_file"
    assert result["error"]["files"][0] == {"scope": "held_out", "path": "tests/test_missing.py"}


def test_real_baseline_candidate_compare_with_held_out(tmp_path):
    repo = tmp_path / "repo"
    (repo / "partner").mkdir(parents=True)
    (repo / "partner/__init__.py").write_text("", encoding="utf-8")
    (repo / "partner/mod.py").write_text("def value():\n    return 1\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests/test_target.py").write_text(
        "from partner.mod import value\n\ndef test_value():\n    assert value() == 2\n", encoding="utf-8")
    (repo / "tests/test_reg.py").write_text("def test_reg():\n    assert True\n", encoding="utf-8")
    (repo / "tests/test_held.py").write_text(
        "def test_held():\n    assert 2 + 2 == 4\n", encoding="utf-8")
    patch = ("--- a/partner/mod.py\n+++ b/partner/mod.py\n@@ -1,2 +1,2 @@\n"
             " def value():\n-    return 1\n+    return 2\n")
    workspace = tmp_path / "ws"
    isolation = matched_execution.isolate(workspace, {
        "unified_diff": patch,
        "reproducer_tests": ["tests/test_target.py::test_value"],
        "regression_tests": ["tests/test_reg.py::test_reg"],
        "held_out_tests": ["tests/test_held.py::test_held"],
        "expectations": [{"test_name": "test_value", "kind": "repair"}],
    }, repo=repo)
    assert isolation.get("ok") is not False, isolation
    experiment_id = isolation["experiment_id"]
    baseline = matched_execution.execute(workspace, experiment_id, "baseline")
    candidate = matched_execution.execute(workspace, experiment_id, "candidate")
    assert baseline["executed"] and candidate["executed"]
    assert baseline["exit_code"] != 0 and candidate["exit_code"] == 0
    comparison = matched_execution.compare(workspace, baseline, candidate)
    assert comparison["decision"] == "promoted", comparison
    assert comparison["metrics"]["baseline"]["held_out_total"] == 1
    assert comparison["metrics"]["candidate"]["held_out_passed"] == 1
    assert comparison["held_out_tests"] == ["tests/test_held.py::test_held"]
