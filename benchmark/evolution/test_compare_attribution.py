"""Per-dimension attribution tests for matched_execution.compare (round 2026-09-17).

Verifies that a candidate which repairs the target defect but adds a new
regression is reported as ``improved=True`` yet ``regression_passed=False``,
with the new regression and the pre-existing blocker separated in
``breakdown`` — never conflated.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import partner.runtime.matched_execution as me


def _receipt(kind, experiment_id, cases):
    return {
        "kind": kind,
        "experiment_id": experiment_id,
        "cases": cases,
        "receipt_path": f"/tmp/{kind}_receipt.json",
        "timed_out": False,
    }


def _case(cls, name, failed):
    return {"class": cls, "name": name, "failed": failed, "error": None, "skipped": False}


def _manifest(experiment_id, expectations, tests=None, regression_tests=None):
    return {
        "experiment_id": experiment_id,
        "tests": tests or [f"benchmark/test_x.py::{e['test_name']}" for e in expectations],
        "regression_tests": regression_tests or ["benchmark/cognition/test_domain_handoff.py"],
        "expectations": expectations,
    }


def test_improved_true_regression_passed_false_with_attribution(monkeypatch, tmp_path):
    exp = "experiment_abc123"
    target = {"test_name": "test_generate", "kind": "fix"}
    invariant = {"test_name": "test_existing_op", "kind": "non_regression"}
    blocker = {"test_name": "test_history", "kind": "non_regression"}

    manifest = _manifest(exp, [target, invariant, blocker])

    before = _receipt("baseline", exp, [
        _case("test_x", "test_generate", True),
        _case("test_x", "test_existing_op", False),
        _case("test_domain_handoff", "test_history", True),
    ])
    after = _receipt("candidate", exp, [
        _case("test_x", "test_generate", False),
        _case("test_x", "test_existing_op", True),
        _case("test_domain_handoff", "test_history", True),
    ])

    monkeypatch.setattr(me, "verify_receipt", lambda ws, ref: before if ref["kind"] == "baseline" else after)
    monkeypatch.setattr(me, "load_manifest", lambda ws, eid: (Path("/tmp"), manifest))

    result = me.compare("/tmp", before, after)

    assert result["improved"] is True
    assert result["regression_passed"] is False
    assert result["decision"] == "rejected"
    assert "test_x::test_generate" in result["breakdown"]["target_fixed"]
    assert "test_x::test_existing_op" in result["breakdown"]["new_regressions"]
    assert "test_domain_handoff::test_history" in result["breakdown"]["existing_blockers"]
    assert "test_x::test_existing_op" not in result["breakdown"]["existing_blockers"]


def test_no_new_regression_promotes(monkeypatch, tmp_path):
    exp = "experiment_def456"
    target = {"test_name": "test_generate", "kind": "fix"}
    invariant = {"test_name": "test_existing_op", "kind": "non_regression"}
    manifest = _manifest(exp, [target, invariant])

    before = _receipt("baseline", exp, [
        _case("test_x", "test_generate", True),
        _case("test_x", "test_existing_op", False),
    ])
    after = _receipt("candidate", exp, [
        _case("test_x", "test_generate", False),
        _case("test_x", "test_existing_op", False),
    ])

    monkeypatch.setattr(me, "verify_receipt", lambda ws, ref: before if ref["kind"] == "baseline" else after)
    monkeypatch.setattr(me, "load_manifest", lambda ws, eid: (Path("/tmp"), manifest))

    result = me.compare("/tmp", before, after)
    assert result["improved"] is True
    assert result["regression_passed"] is True
    assert result["decision"] == "promoted"
    assert result["breakdown"]["new_regressions"] == []
