"""Composite flow + handler code candidate preflight and canary orchestration."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
DEFS = ROOT / "partner/event_flows/definitions"


def _flow_document() -> dict:
    document = json.loads((DEFS / "research_brief__1.1.0.json").read_text(encoding="utf-8"))
    document["version"] = "1.2.7"
    for node in document["nodes"]:
        if node["node_id"] == "execute":
            node["parameters"] = {"inline_execute": True}
    return document


def _diff(path: str, body: str) -> str:
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1,1 +1,2 @@\n old\n+{body}\n")


def test_code_patch_paths_and_flow_event_types():
    from partner.evolution.flow_code import code_patch_paths, flow_event_types

    diff = _diff("partner/events/project.py", 'ACTION = "project.action_execute"')
    assert code_patch_paths(diff) == ["partner/events/project.py"]
    assert "project.action_execute" in flow_event_types(_flow_document())


def test_composite_preflight_accepts_handler_patch_for_flow_event():
    from partner.evolution.flow_code import validate_flow_code_candidate

    diff = _diff("partner/events/project.py", 'ACTION = "project.action_execute"')
    result = validate_flow_code_candidate(ROOT, _flow_document(), diff)
    assert result["ok"] is True, result["problems"]
    assert "project.action_execute" in result["referenced_event_types"]


def test_composite_preflight_rejects_frozen_or_unrelated_patch():
    from partner.evolution.flow_code import validate_flow_code_candidate

    frozen = _diff("partner/governance/freeze_boundary.yaml", "x: 1")
    result = validate_flow_code_candidate(ROOT, _flow_document(), frozen)
    assert result["ok"] is False
    assert any("frozen" in problem for problem in result["problems"])

    unrelated = _diff("partner/events/project.py", "# no event type here")
    result2 = validate_flow_code_candidate(ROOT, _flow_document(), unrelated)
    assert result2["ok"] is False
    assert any("does not reference" in problem for problem in result2["problems"])


def test_composite_canary_reuses_worktree_and_cleans_up(tmp_path, monkeypatch):
    from partner.evolution import flow_code

    diff = _diff("partner/events/project.py", 'ACTION = "project.action_execute"')
    repo = tmp_path / "fake_repo"
    repo.mkdir()
    monkeypatch.setattr(flow_code, "_prepare_worktree",
                        lambda root, patch, out: {"ok": True, "repo": str(repo),
                                                  "cleanup": True})
    cleaned = []
    monkeypatch.setattr(flow_code, "_cleanup_worktree",
                        lambda root, path: cleaned.append(path))
    seen = {}

    def fake_evaluate(repo_path, document, **kwargs):
        seen["repo"] = str(repo_path)
        seen["kwargs"] = kwargs
        return {"ok": True, "decision": "promoted", "baseline_seconds": 10.0,
                "candidate_seconds": 9.0, "scenario_ids": kwargs.get("scenario_ids")}

    monkeypatch.setattr(flow_code, "evaluate_flow_candidate", fake_evaluate)
    receipt = flow_code.evaluate_flow_code_candidate(
        ROOT, _flow_document(), diff, scenario_ids=["research_brief_papers"],
        workspace_root=tmp_path, config_source=tmp_path, attempts=1)
    assert receipt["ok"] is True and receipt["decision"] == "promoted"
    assert seen["repo"] == str(repo)
    assert cleaned == [str(repo)]
    assert (tmp_path / "state/evolution/composite" / receipt["composite_id"] / "composite.json").is_file()


def test_freeze_boundary_protects_canary_evaluator_and_scenarios():
    from partner.events.improvement.self_evolution import _freeze_boundary_check

    for target in ("benchmark/flow_canary/scenarios/research_brief_papers/scenario.json",
                   "partner/evolution/flow_canary.py",
                   "partner/evolution/flow_search.py"):
        result = _freeze_boundary_check([target])
        assert result["violated"] is True, target
