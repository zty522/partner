"""Model-generated multi-node flow candidates stay schema/canary constrained."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_parse_designs_accepts_fenced_json_and_drops_empty_operations():
    from partner.evolution.flow_designer import parse_designs

    raw = "```json\n" + json.dumps({"candidates": [
        {"name": "a", "hypothesis": "h", "operations": [{"op": "remove_node", "node_id": "inspect"}]},
        {"name": "empty", "operations": []},
        {"name": "b", "operations": [{"op": "set_parameters", "node_id": "execute",
                                      "parameters": {"inline_execute": True}}]},
    ]}) + "\n```"
    parsed = parse_designs(raw)
    assert [row["name"] for row in parsed] == ["a", "b"]
    assert parse_designs("not json") == []


def test_design_prompt_contains_evidence_and_rules():
    from partner.evolution.flow_designer import build_design_prompt
    from partner.evolution.flow_proposals import _active_document

    document = _active_document("research_brief")
    prompt = build_design_prompt("research_brief", document, {
        "nodes": {"execute": {"avg_seconds": 20}},
        "benchmark": {"pass_rate": 1.0},
        "usage_backlog": [{"kind": "slow_job"}],
        "knowledge_refs": [{"id": "k1"}],
    }, count=2)
    assert "research_brief" in prompt and "execute" in prompt
    assert "delivery.send_text" in prompt and "candidates" in prompt
    assert "slow_job" in prompt and "k1" in prompt


def test_propose_candidates_validates_each_independently(tmp_path):
    from partner.evolution.flow_designer import propose_candidates

    def fake_chat(workspace, prompt):
        return json.dumps({"candidates": [
            {"name": "valid", "hypothesis": "speed",
             "operations": [{"op": "set_parameters", "node_id": "execute",
                             "parameters": {"inline_execute": True}}]},
            {"name": "breaks-delivery",
             "operations": [{"op": "remove_node", "node_id": "send"}]},
        ]})

    result = propose_candidates(ROOT, tmp_path, "research_brief", count=2,
                                model_call=fake_chat)
    assert result["ok"] is True
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["designer"]["name"] == "valid"
    assert result["rejected"] and result["rejected"][0]["name"] == "breaks-delivery"
    assert "invalid candidate" in result["rejected"][0]["error"]


def test_propose_candidates_handles_model_failure(tmp_path):
    from partner.evolution.flow_designer import propose_candidates

    def broken(workspace, prompt):
        raise RuntimeError("model down")

    result = propose_candidates(ROOT, tmp_path, "research_brief", model_call=broken)
    assert result["ok"] is False
    assert "model down" in result["error"]
