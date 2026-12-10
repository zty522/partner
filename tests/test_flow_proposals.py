"""Evidence-driven flow proposals (drop one latency node, rewire dependents)."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _profile(tmp_path: Path, events: list[dict]) -> None:
    directory = tmp_path / "state/run_logs/job_1"
    directory.mkdir(parents=True)
    (directory / "events.jsonl").write_text(
        "\n".join(json.dumps(row) for row in events) + "\n", encoding="utf-8")


def test_latency_profile_aggregates_finished_events(tmp_path):
    from partner.evolution.flow_proposals import node_latency_profile

    _profile(tmp_path, [
        {"flow_type": "research_brief", "phase": "finished", "node_id": "execute", "duration_ms": 20000},
        {"flow_type": "research_brief", "phase": "finished", "node_id": "critic", "duration_ms": 30000},
        {"flow_type": "research_brief", "phase": "started", "node_id": "execute", "duration_ms": 0},
        {"flow_type": "project_iteration", "phase": "finished", "node_id": "critic", "duration_ms": 90000},
    ])
    profile = node_latency_profile(tmp_path, "research_brief")
    assert profile["nodes"]["critic"]["avg_seconds"] == 30.0
    assert profile["nodes"]["critic"]["samples"] == 1
    assert profile["nodes"]["execute"]["avg_seconds"] == 20.0


def test_proposal_drops_highest_latency_removable_node_and_rewires(tmp_path):
    from partner.evolution.flow_proposals import propose_for_flow

    _profile(tmp_path, [
        {"flow_type": "research_brief", "phase": "finished", "node_id": "compose", "duration_ms": 25000},
        {"flow_type": "research_brief", "phase": "finished", "node_id": "execute", "duration_ms": 20000},
        {"flow_type": "research_brief", "phase": "finished", "node_id": "verify", "duration_ms": 9000},
    ])
    proposal = propose_for_flow(ROOT, tmp_path, "research_brief")
    assert proposal["ok"] is True
    assert proposal["removed_nodes"] == ["compose"]
    assert proposal["from_version"] == "1.1.0"
    assert proposal["to_version"] == "1.2.0"
    nodes = {node["node_id"]: node for node in proposal["flow_document"]["nodes"]}
    assert "compose" not in nodes
    assert nodes["send"]["depends_on"] == ["verify"]
    from partner.evolution.flow_candidate import validate_flow_candidate

    validation = validate_flow_candidate(ROOT, proposal["flow_document"])
    assert validation["ok"] is True, validation["problems"]


def test_proposal_can_target_explicit_node_and_rejects_unknown(tmp_path):
    from partner.evolution.flow_proposals import propose_for_flow

    _profile(tmp_path, [])
    proposal = propose_for_flow(ROOT, tmp_path, "research_brief", node_id="compose")
    assert proposal["removed_nodes"] == ["compose"]
    try:
        propose_for_flow(ROOT, tmp_path, "research_brief", node_id="no_such_node")
    except ValueError as exc:
        assert "not found" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("unknown node must be rejected")
