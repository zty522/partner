"""Improvement-domain unit tests."""
from __future__ import annotations
import json
import sys
import pathlib
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_opportunity_record_serialization():
    from partner.improvement.opportunity import OpportunityRecord
    opp = OpportunityRecord(
        opportunity_id="opp-test",
        origin="runtime_observation",
        type="optimize",
        instance_id="02",
        scope="partner",
        capability="internal-mechanism",
        current_behavior="observed",
        desired_behavior="improved",
        evidence_refs=["a", "b"],
    )
    d = opp.to_dict()
    assert d["opportunity_id"] == "opp-test"
    assert d["status"] == "draft"
    opp2 = OpportunityRecord(**d)
    assert opp2.opportunity_id == opp.opportunity_id


def test_evidence_bundle_sealed_cycle(tmp_path):
    manifest_path = tmp_path / "sealed_cycle.json"
    fake_file = tmp_path / "partner/events/sample.py"
    fake_file.parent.mkdir(parents=True)
    fake_file.write_text("x = 1")
    import hashlib
    sha = hashlib.sha256(fake_file.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps({
        "project_id": "partner",
        "root_event_id": "evt-x",
        "files": [{"path": str(fake_file), "sha256": sha}],
    }))

    class FakeCtx:
        workspace = str(tmp_path)
        instance_id = "02"
        job_id = "j1"

    from partner.improvement.opportunity import EvidenceBundle
    bundle = EvidenceBundle.from_sealed_cycle(str(manifest_path), FakeCtx())
    assert bundle.origin == "sealed_project_cycle"
    bundle_path = bundle.write(tmp_path)
    assert pathlib.Path(bundle_path).exists()
    loaded = json.loads(pathlib.Path(bundle_path).read_text())
    assert loaded["origin"] == "sealed_project_cycle"


def test_evidence_bundle_runtime_observation(tmp_path):
    fake_file = tmp_path / "sample.py"
    fake_file.write_text("x = 1")
    from partner.improvement.opportunity import EvidenceBundle
    bundle = EvidenceBundle.from_runtime_observation("02", [str(fake_file)],
        boundary="internal partner only")
    bundle_path = bundle.write(tmp_path)
    loaded = json.loads(pathlib.Path(bundle_path).read_text())
    assert loaded["origin"] == "runtime_observation"
    assert len(loaded["file_refs"]) == 1


def test_evidence_bundle_external_learning(tmp_path):
    fake_file = tmp_path / "sample.py"
    fake_file.write_text("x = 1")
    from partner.improvement.opportunity import EvidenceBundle
    bundle = EvidenceBundle.from_external_learning(
        "02", [str(fake_file)], ["https://example.com/paper"],
        boundary="external sources read")
    bundle_path = bundle.write(tmp_path)
    loaded = json.loads(pathlib.Path(bundle_path).read_text())
    assert loaded["origin"] == "external_learning_opportunity"
    assert "https://example.com/paper" in loaded["extras"]["source_uris"]


def test_improvement_recall_returns_bundles_and_opps(tmp_path):
    from partner.improvement.opportunity import OpportunityRecord, EvidenceBundle
    opp = OpportunityRecord(
        opportunity_id="opp-r", origin="runtime_observation", type="optimize",
        instance_id="02", scope="partner", capability="x",
        current_behavior="y", desired_behavior="z", evidence_refs=[])
    opp.write(tmp_path)
    bundle = EvidenceBundle.from_runtime_observation("02", [], boundary="x")
    bundle.write(tmp_path)
    import types
    ctx = types.SimpleNamespace(workspace=str(tmp_path), job_id="j", instance_id="02")
    from partner.events.improvement import improvement_recall
    result = improvement_recall(ctx, {})
    so = result["semantic_output"]
    assert so["recall_summary"]["opp_count"] >= 1
    assert so["recall_summary"]["bundle_count"] >= 1


def test_improvement_evidence_seal_runtime(tmp_path, monkeypatch):
    fake = tmp_path / "partner/events"
    fake.mkdir(parents=True)
    (fake / "autonomous_evolution.py").write_text("x = 1")
    (fake / "evolution.py").write_text("y = 2")
    import partner.improvement.opportunity as opp_mod
    monkeypatch.setattr(opp_mod, "_git_head", lambda: "abc123")
    orig_sha = opp_mod._sha
    monkeypatch.setattr(opp_mod, "_sha", lambda p: orig_sha(tmp_path / p))
    orig_files_with_hash = opp_mod._files_with_hash
    monkeypatch.setattr(opp_mod, "_files_with_hash",
        lambda paths: [{"path": str(p), "sha256": orig_sha(p)} for p in paths])
    import types
    ctx = types.SimpleNamespace(workspace=str(tmp_path), job_id="j", instance_id="02")
    from partner.events.improvement import improvement_evidence_seal
    result = improvement_evidence_seal(ctx, {})
    so = result["semantic_output"]
    assert so["bundle_id"].startswith("bundle-")
    assert pathlib.Path(so["bundle_path"]).exists()


def test_improvement_opportunity_assess_no_fabrication(tmp_path, monkeypatch):
    import types
    ctx = types.SimpleNamespace(workspace=str(tmp_path), job_id="j", instance_id="02")
    import partner.events.improvement as imp_mod
    monkeypatch.setattr(imp_mod, "saved_hop", lambda c, p, n: {})
    from partner.events.improvement import improvement_opportunity_assess
    result = improvement_opportunity_assess(ctx, {})
    so = result["semantic_output"]
    assert so["opportunities"] == []
    assert so["no_probe_evidence"] is True


def test_improvement_opportunity_select_limits_count(tmp_path):
    from partner.improvement.opportunity import OpportunityRecord
    for i in range(3):
        OpportunityRecord(
            opportunity_id=f"opp-s{i}",
            origin="runtime_observation", type="optimize",
            instance_id="02", scope="partner", capability=f"c{i}",
            current_behavior="a", desired_behavior="b", evidence_refs=[]
        ).write(tmp_path)
    import types
    ctx = types.SimpleNamespace(workspace=str(tmp_path), job_id="j", instance_id="02")
    from partner.events.improvement import improvement_opportunity_select
    result = improvement_opportunity_select(ctx, {"max_opportunities": 2, "flow_outputs":{"opportunity_assess":{"semantic_output":{"opportunities":[{"opportunity_id":f"opp-s{i}"} for i in range(3)]}}}})
    so = result["semantic_output"]
    assert so["selection_count"] == 2


def test_improvement_experiment_request_spawns_child(tmp_path, monkeypatch):
    from partner.improvement.opportunity import OpportunityRecord
    OpportunityRecord(
        opportunity_id="opp-e", origin="runtime_observation", type="optimize",
        instance_id="02", scope="partner", capability="x",
        current_behavior="a", desired_behavior="b", evidence_refs=["x.py"],
        status="selected",
    ).write(tmp_path)
    import types
    import partner.events.improvement as imp_mod
    monkeypatch.setattr(imp_mod, "saved_hop", lambda c, p, n: {
        "selected": [{"opportunity_id": "opp-e", "evidence_refs": ["x.py"]}],
    })
    ctx = types.SimpleNamespace(workspace=str(tmp_path), job_id="j", instance_id="02")
    from partner.events.improvement import improvement_experiment_request
    result = improvement_experiment_request(ctx, {
        "intent_contract": {"execution_constraints": {"evolution_apply": True}},
        "node_id": "experiment_request",
    })
    so = result["semantic_output"]
    assert so["cycle_child"]["flow"] == "autonomous_evolution"
    assert so["cycle_child"]["context"]["experiment_context"]["opportunity_id"] == "opp-e"
    assert so["cycle_child"]["context"]["experiment_context"]["apply_authorized"] is True


def test_improvement_experiment_request_honors_learning_only_boundary(tmp_path, monkeypatch):
    """An explicit learning-only request must never spawn self-evolution."""
    import types
    import partner.events.improvement as imp_mod
    monkeypatch.setattr(imp_mod, "saved_hop", lambda c, p, n: {
        "selected": [{"opportunity_id": "opp-learning", "evidence_refs": ["paper.pdf"]}],
    })
    ctx = types.SimpleNamespace(workspace=str(tmp_path), job_id="j", instance_id="03")
    result = imp_mod.improvement_experiment_request(ctx, {
        "intent_contract": {"execution_constraints": {"evolution_cycle": False}},
        "node_id": "experiment_request",
    })
    so = result["semantic_output"]
    assert so["status"] == "no_experiment"
    assert so["evolution_cycle"] is False
    assert "cycle_child" not in so


def test_local_ideas_bind_hashes_and_verified_quote_spans():
    from partner.events.local_learning import _attach_source_evidence
    ideas = [{"source_basis": ["/external/paper.pdf"]}]
    readings = [{"path": "/external/paper.pdf", "source_sha256": "abc",
                 "excerpt_sha256": "def"}]
    mechanisms = {"claims": [{"path": "/external/paper.pdf", "quote_id": "q2",
                                "quote": "observed text", "claim": "bounded claim"}]}
    enriched = _attach_source_evidence(ideas, readings, mechanisms)
    evidence = enriched[0]["source_evidence"][0]
    assert evidence["source_sha256"] == "abc"
    assert evidence["quote_spans"][0]["quote_id"] == "q2"


def test_improvement_finish_returns_terminal():
    import types
    ctx = types.SimpleNamespace(workspace="/tmp", job_id="j", instance_id="02")
    from partner.events.improvement import improvement_finish
    result = improvement_finish(ctx, {"mode": "self_improvement"})
    so = result["semantic_output"]
    assert so["finished"] is True
    assert so["mode"] == "self_improvement"


def test_improvement_flows_registered():
    from partner.event_flows import build_flow_registry
    r = build_flow_registry()
    self_flow = r.get("self_improvement_cycle")
    learn_flow = r.get("learning_improvement_cycle")
    assert self_flow.version == "1.4.0"
    assert learn_flow.version == "1.8.0"
    assert any(node.event_type == "improvement.local_idea_record"
               for node in learn_flow.nodes)
    assert {"improvement.local_read", "improvement.local_compare"} <= {n.event_type for n in learn_flow.nodes}
    self_events = {n.event_type for n in self_flow.nodes}
    assert "improvement.observe_plan" in self_events
    assert "improvement.observe_execute" in self_events
    assert "improvement.experiment_request" in self_events
    learn_events = {n.event_type for n in learn_flow.nodes}
    assert "improvement.observe_plan" not in learn_events
    # Both flows must have a legal root (no cycle).
    assert any(not n.depends_on for n in self_flow.nodes)
    assert any(not n.depends_on for n in learn_flow.nodes)
    assert "improvement.experiment_request" in learn_events


def test_improvement_handlers_registered_in_event_catalog():
    from partner.events import builtin_definitions
    defs = builtin_definitions()
    types_ = {d.name for d in defs}
    for required in (
        "improvement.recall", "improvement.observe_plan", "improvement.observe_execute",
        "improvement.evidence_seal", "improvement.opportunity_assess",
        "improvement.opportunity_select", "improvement.experiment_request",
        "improvement.outcome_settle", "improvement.memory_consolidate",
        "improvement.finish",
    ):
        assert required in types_, f"missing {required}"


def test_memory_recall_returns_lessons():
    from partner.memory.event_memory import EventMemory
    em = EventMemory("/tmp")
    em.append_semantic("lesson", {"summary": "x", "scope": "partner"})
    out = em.recall()
    assert "lessons" in out
    assert any(r.get("summary") == "x" for r in out["lessons"])


if __name__ == "__main__":
    import sys
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
