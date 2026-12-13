"""Explicit user change requests are first-class self-evolution targets."""
from __future__ import annotations


def test_user_change_request_detection():
    from partner.events.improvement.improvement import _looks_like_user_change_request

    prompt = ("系统自进化请求：改进 Partner Web 工作台的气泡呈现，"
              "把轨迹链放在正文前，表格做成独立 block。")
    assert _looks_like_user_change_request(prompt)
    assert not _looks_like_user_change_request("调研心肌数字孪生相关论文")


def test_user_instruction_issue_is_explicit_and_not_timestamp():
    from partner.events.improvement.improvement import _user_instruction_issue

    issue = _user_instruction_issue({
        "desired_behavior": "把工作气泡的轨迹链放到正文前面，表格独立可复制",
        "evidence_refs": ["/tmp/request"],
    })
    assert issue["id"].startswith("user-request-")
    assert issue["origin"] == "user_instruction"
    assert issue["user_request"].startswith("把工作气泡")
    assert "timestamp" not in issue["symptom"].lower()
    assert issue["reproducer"]
    assert issue["independent_evaluator"]


def test_opportunity_assess_freezes_user_change_request(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    import partner.events.improvement.improvement as imp

    job_id = "job_fake_evolution"
    (tmp_path / "state/application/jobs").mkdir(parents=True)
    (tmp_path / f"state/application/jobs/{job_id}.json").write_text(json.dumps({
        "job_id": job_id,
        "request": "系统自进化请求：把气泡轨迹放到正文前，表格做成独立可复制 block。",
        "status": "running",
    }))
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id=job_id, instance_id="01",
                          working_dir=str(tmp_path / "work"))
    monkeypatch.setattr(imp, "saved_hop", lambda ctx, params, node: {})
    out = imp.improvement_opportunity_assess(ctx, {})
    selected = out["semantic_output"]["opportunities"]
    assert selected[0]["origin"] == "user_instruction"
    assert "轨迹" in selected[0]["desired_behavior"]


def test_experiment_request_uses_user_issue(monkeypatch):
    from types import SimpleNamespace
    import partner.events.improvement.improvement as imp

    target = {
        "opportunity_id": "opp-user-1", "origin": "user_instruction",
        "desired_behavior": "把气泡轨迹放到正文前，表格独立可复制",
        "evidence_refs": [],
    }
    values = {
        "opportunity_select": {"selected": [target]},
        "observe_execute": {"job_facts": []},
    }
    monkeypatch.setattr(imp, "saved_hop", lambda ctx, params, node: values.get(node, {}))
    ctx = SimpleNamespace(workspace="/tmp/ws", job_id="job_x", instance_id="01",
                          working_dir="/tmp/ws/work")
    out = imp.improvement_experiment_request(ctx, {
        "intent_contract": {"execution_constraints": {"evolution_cycle": True}},
    })
    issue = out["semantic_output"]["cycle_child"]["context"]["experiment_context"]["issue"]
    assert issue["origin"] == "user_instruction"
    assert issue["user_request"].startswith("把气泡轨迹")
    assert "timestamp" not in issue["symptom"].lower()


def test_evolution_patch_boundary_includes_frontend_sources():
    import pytest
    from partner.runtime import evolution_experiment as experiment

    assert experiment.safe_source("partner/web/frontend_src/src/styles.css").is_file()
    assert experiment.safe_source(
        "partner/web/frontend_src/src/components/WorkBubble.tsx").is_file()
    with pytest.raises(ValueError):
        experiment.safe_source("README.md")


def test_source_inventory_prioritizes_frontend_for_presentation_requests():
    from partner.events.improvement.autonomous_evolution import _source_inventory

    inventory = _source_inventory()
    assert any("/frontend_src/src/" in path for path in inventory)
    assert any(path.endswith((".tsx", ".css")) for path in inventory)


def test_frontend_runtime_dom_layout_hack_is_rejected(tmp_path):
    from partner.events.improvement.autonomous_evolution import _candidate_static_check

    target = tmp_path / "partner/web/frontend_src/src/components/Bubble.tsx"
    target.parent.mkdir(parents=True)
    target.write_text("export function Bubble() { return <div />; }\n")
    problems = _candidate_static_check(str(tmp_path), [{
        "path": "partner/web/frontend_src/src/components/Bubble.tsx",
        "old": "export function Bubble() { return <div />; }",
        "new": ("export function Bubble() { document.querySelectorAll('.work-card')"
                ".forEach((node) => node.style.order = '1'); return <div />; }"),
    }])
    assert any("运行时 DOM 操纵" in problem for problem in problems)
