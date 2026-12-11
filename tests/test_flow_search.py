"""Multi-candidate canary search ranks quality-first and reuses one baseline."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFS = ROOT / "partner/event_flows/definitions"


def _candidate(version: str) -> dict:
    document = json.loads((DEFS / "research_brief__1.1.0.json").read_text(encoding="utf-8"))
    document["version"] = version
    return document


def test_search_ranks_promoted_candidates_by_quality_then_speed(tmp_path):
    from partner.evolution.flow_search import evaluate_flow_candidates

    outcomes = [
        {"ok": True, "status": "done", "seconds": 100.0},   # shared baseline
        {"ok": True, "status": "done", "seconds": 90.0},    # candidate 0
        {"ok": True, "status": "done", "seconds": 80.0},    # candidate 1
        {"ok": False, "status": "done", "seconds": 10.0},   # candidate 2 (fast but fails)
    ]
    calls = []

    def runner(repo, scenario, **kwargs):
        calls.append(kwargs.get("flows_dir"))
        return dict(outcomes[len(calls) - 1])

    documents = [_candidate("1.2.0"), _candidate("1.2.1"), _candidate("1.2.2")]
    receipt = evaluate_flow_candidates(
        ROOT, documents, scenario_ids=["research_brief_papers"],
        workspace_root=tmp_path, runner=runner)
    assert receipt["ok"] is True
    assert receipt["decision"] == "promoted"
    assert receipt["selected_index"] == 1
    assert [row["index"] for row in receipt["ranking"]] == [1, 0, 2]
    # one baseline + one run per candidate
    assert sum(1 for value in calls if value is None) == 1
    assert len(calls) == 4
    saved = list((tmp_path / "state/evolution/search").glob("*/search.json"))
    assert saved and json.loads(saved[0].read_text())["search_id"] == receipt["search_id"]


def test_search_rejects_when_all_candidates_fail(tmp_path):
    from partner.evolution.flow_search import evaluate_flow_candidates

    def runner(repo, scenario, **kwargs):
        return {"ok": False, "status": "done", "seconds": 5.0,
                "missing_files": ["submission.json"]}

    receipt = evaluate_flow_candidates(
        ROOT, [_candidate("1.2.3"), _candidate("1.2.4")],
        scenario_ids=["research_brief_papers"],
        workspace_root=tmp_path, runner=runner)
    assert receipt["ok"] is False
    assert receipt["decision"] == "rejected"
    assert all(not row["ok"] for row in receipt["candidates"])


def test_search_quality_regression_is_not_selected(tmp_path):
    from partner.evolution.flow_search import evaluate_flow_candidates

    outcomes = [
        {"ok": True, "status": "done", "seconds": 100.0, "quality": {"ok": True, "score": 1.0}},
        {"ok": True, "status": "done", "seconds": 50.0, "quality": {"ok": True, "score": 0.5}},
        {"ok": True, "status": "done", "seconds": 70.0, "quality": {"ok": True, "score": 1.0}},
    ]
    calls = []

    def runner(repo, scenario, **kwargs):
        calls.append(kwargs.get("flows_dir"))
        return dict(outcomes[len(calls) - 1])

    receipt = evaluate_flow_candidates(
        ROOT, [_candidate("1.2.5"), _candidate("1.2.6")],
        scenario_ids=["research_brief_papers"],
        workspace_root=tmp_path, runner=runner)
    # candidate 0 is much faster but quality 0.5 < baseline 1.0 => not promoted
    assert receipt["candidates"][0]["quality_regressed"] is True
    assert receipt["selected_index"] == 1
    assert receipt["decision"] == "promoted"
