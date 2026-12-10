"""research_brief: local-evidence research flow (registration + routing)."""
from __future__ import annotations

from pathlib import Path


def test_research_brief_flow_is_registered_with_short_chain():
    from partner.event_flows.registry import build_flow_registry

    flow = build_flow_registry("").get("research_brief")
    assert flow.version == "1.0.0"
    assert [node.node_id for node in flow.nodes] == [
        "understand", "inspect", "research", "plan", "execute", "verify",
        "compose", "critic", "send", "delivery_verify",
    ]
    assert flow.node("research").event_type == "active_learning.source_retrieve"
    assert flow.node("plan").depends_on == ("understand", "inspect", "research")
    assert flow.node("execute").event_type == "project.action_execute"
    assert flow.node("execute").parameters == {"inline_execute": True}
    # No settlement/evolution/promotion machinery in a research brief.
    assert not any(node.event_type.startswith(("core.", "evolution.", "notes."))
                   for node in flow.nodes)


def test_local_evidence_research_routing_helper(tmp_path):
    from partner.routing import local_evidence_paths, local_evidence_research

    (tmp_path / "papers").mkdir()
    (tmp_path / "papers" / "p1.md").write_text("# Paper A", encoding="utf-8")
    (tmp_path / "external").mkdir()
    assert local_evidence_paths("阅读 papers/ 下的论文", tmp_path) == ["papers"]
    assert local_evidence_research("阅读 papers/ 下的论文并写报告", tmp_path) is True
    # external/latest wording keeps the project flow
    assert local_evidence_research("检索 papers/ 方向的最新外部论文", tmp_path) is False
    # negated external request stays local
    assert local_evidence_research(
        "只处理工作区文件，不要做外部检索；阅读 papers/ 里的论文", tmp_path) is True
    # a research request without existing local paths is not scoped here
    assert local_evidence_research("调研 2026 RSI 的代表性论文", tmp_path) is False


def test_local_evidence_research_turn_pins_research_brief(monkeypatch, tmp_path):
    from partner.application import orchestrator
    from partner.web import chat as chat_store
    from partner.web import turn

    (tmp_path / "papers").mkdir()
    (tmp_path / "papers" / "p1.md").write_text("# Paper A", encoding="utf-8")
    captured: dict = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)

        class _Result:
            job_id = "job_research_brief_1"

        return _Result()

    monkeypatch.setattr(orchestrator, "orchestrate_submit", fake_submit)
    monkeypatch.setattr(chat_store, "update_message", lambda **kwargs: None)
    monkeypatch.setattr(turn, "_append_work_step", lambda *a, **k: None)
    monkeypatch.setattr(turn, "_start_monitor", lambda *a, **k: None)
    monkeypatch.setattr(turn, "model_catalog", lambda workspace: {})
    job_id = turn.start_work(
        tmp_path, "conv-rb", "msg-rb",
        "阅读 papers/ 目录下的全部论文并写 report.md 做对比")
    assert job_id == "job_research_brief_1"
    contract = captured["intent_contract"]
    assert contract["workstream_type"] == "research_brief"
    assert contract["research_intent"] is True
    assert contract["execution_constraints"]["evolution_cycle"] is False
