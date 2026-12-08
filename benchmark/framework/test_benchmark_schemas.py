"""Static tests for partner.benchmark.schemas (M3).

Written but not executed tonight. Run with::

    PYTHONPATH=. pytest benchmark/framework/test_benchmark_schemas.py -v
"""
from __future__ import annotations

import copy

import pytest


def _base_run() -> dict:
    return {
        "run_id": "run_test_001",
        "protocol_id": "PCI-H1H4-v1",
        "parent_run_id": None,
        "code_sha": "deadbeef" * 8,
        "code_dirty": False,
        "model": "minimax/MiniMax-M3",
        "tool_permissions": ["fs.read"],
        "budget": {"wallclock_seconds": 600, "llm_calls": 50},
        "random_seed": 0,
        "started_at": "2026-09-17T19:00:00+00:00",
        "state": "draft",
        "schema_version": "benchmark/v1",
    }


def test_run_manifest_minimal():
    from partner.benchmark.schemas import RunManifest
    rm = RunManifest.from_dict(_base_run())
    assert rm.run_id == "run_test_001"
    assert rm.state == "draft"


def test_run_manifest_invalid_state_rejected():
    from partner.benchmark.schemas import RunManifest
    bad = copy.deepcopy(_base_run())
    bad["state"] = "draftish"
    with pytest.raises(ValueError):
        RunManifest.from_dict(bad)


def test_run_manifest_schema_version_must_match():
    from partner.benchmark.schemas import RunManifest
    bad = copy.deepcopy(_base_run())
    bad["schema_version"] = "benchmark/v0"
    with pytest.raises(ValueError):
        RunManifest.from_dict(bad)


def test_score_confidence_interval_must_be_pair_or_null():
    from partner.benchmark.schemas import Score
    base = {
        "score_id": "s1", "run_id": "run_test_001",
        "metric_name": "m", "direction": "higher_is_better",
        "value": 0.5, "confidence_interval": None,
        "missing_reason": None, "schema_version": "benchmark/v1",
    }
    s = Score.from_dict(base)
    assert s.confidence_interval is None
    bad = copy.deepcopy(base)
    bad["confidence_interval"] = [0.1]
    with pytest.raises(ValueError):
        Score.from_dict(bad)


def test_issue_root_cause_confidence_must_be_in_unit_interval():
    from partner.benchmark.schemas import Issue
    base = {
        "issue_id": "i1", "run_id": "run_test_001",
        "category": "infrastructure", "severity": "info",
        "summary": "x", "evidence_refs": [], "reproduction_command": "x",
        "expected": "x", "actual": "x", "root_cause_confidence": 0.5,
        "schema_version": "benchmark/v1",
    }
    Issue.from_dict(base)
    bad = copy.deepcopy(base)
    bad["root_cause_confidence"] = 1.5
    with pytest.raises(ValueError):
        Issue.from_dict(bad)


def test_annotation_label_must_be_allowed():
    from partner.benchmark.schemas import Annotation
    bad = {
        "annotation_id": "a1", "task_id": "t1",
        "label": "vibes", "evidence_refs": [],
        "annotation_pending": True, "schema_version": "benchmark/v1",
    }
    with pytest.raises(ValueError):
        Annotation.from_dict(bad)


def test_evolution_attempt_decision_must_be_allowed():
    from partner.benchmark.schemas import EvolutionAttempt
    bad = {
        "attempt_id": "e1", "run_id": "run_test_001",
        "parent_attempt_id": None, "decision": "maybe",
        "evidence_refs": [], "hypothesis": "h",
        "expected_effect_size": 0.0, "observed_effect_size": 0.0,
        "schema_version": "benchmark/v1",
    }
    with pytest.raises(ValueError):
        EvolutionAttempt.from_dict(bad)
