# -*- coding: utf-8 -*-
"""Quick-profile short flow: one bounded action, no deep reflection loop.

The quick classification is deterministic (``partner.routing``) and selects
``quick_action`` at submit time; the executor's entry decision confirms the
profile and never upgrades a quick flow to the deep profile.
"""
from __future__ import annotations

from pathlib import Path

import pytest


def test_quick_action_flow_is_registered_with_a_short_chain():
    from partner.event_flows.registry import build_flow_registry

    flow = build_flow_registry("").get("quick_action")
    assert flow.version == "1.0.0"
    assert [node.node_id for node in flow.nodes] == [
        "understand", "inspect", "plan", "execute", "verify", "compose",
        "send", "delivery_verify",
    ]
    # The action needs the inspected project root: quick turns may read local
    # files, and without an inspected anchor the action would list its own
    # temporary runtime directory instead of the workspace.
    assert flow.node("plan").depends_on == ("understand", "inspect")
    # No notification gate: the quick flow always delivers its composed text.
    assert all(not node.when_output for node in flow.nodes)
    assert flow.node("execute").event_type == "project.action_execute"
    assert flow.node("execute").continue_on_failure is True


def _capture_start_work(monkeypatch, tmp_path: Path, text: str) -> dict:
    from partner.application import orchestrator
    from partner.web import chat as chat_store
    from partner.web import turn

    captured: dict = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)

        class _Result:
            job_id = "job_quickflow0000001"

        return _Result()

    monkeypatch.setattr(orchestrator, "orchestrate_submit", fake_submit)
    monkeypatch.setattr(chat_store, "update_message", lambda **kwargs: None)
    monkeypatch.setattr(turn, "_append_work_step", lambda *a, **k: None)
    monkeypatch.setattr(turn, "_start_monitor", lambda *a, **k: None)
    monkeypatch.setattr(turn, "model_catalog", lambda workspace: {})
    monkeypatch.setattr(turn, "_recent_messages", lambda *a, **k: [])
    job_id = turn.start_work(tmp_path, "conv-quick", "msg-quick", text)
    assert job_id == "job_quickflow0000001"
    return captured


def test_local_read_turn_carries_the_quick_profile(monkeypatch, tmp_path):
    captured = _capture_start_work(
        monkeypatch, tmp_path,
        "读取工作区根目录，列出前 5 个条目，并用一句话总结。")
    contract = captured["intent_contract"]
    assert contract["entry"] == "turn"
    assert contract["profile"] == "quick"
    assert contract["execution_constraints"]["profile"] == "quick"
    assert contract["research_intent"] is False


def test_research_turn_stays_on_the_deep_profile(monkeypatch, tmp_path):
    captured = _capture_start_work(
        monkeypatch, tmp_path, "帮我检索一下最新的文献并调研这个问题")
    contract = captured["intent_contract"]
    assert contract["profile"] == "deep"
    assert contract["research_intent"] is True
    assert contract["execution_constraints"]["profile"] == "deep"


def test_chat_turn_does_not_pin_a_work_profile(monkeypatch, tmp_path):
    captured = _capture_start_work(monkeypatch, tmp_path, "你好")
    contract = captured["intent_contract"]
    assert "profile" not in contract
    assert "profile" not in (contract.get("execution_constraints") or {})


def test_contract_receipt_block_is_not_duplicated_in_the_bubble():
    from partner.web.turn import _dedupe_contract_lines

    body = (
        "已完成读取。\n"
        "\u3010\u4ea7\u51fa\u3011first block\n"
        "\u3010\u672a\u89e3\u51b3\u3011first tail\n"
        "科学主张已通过分层核验\n"
        "\u3010\u4ea7\u51fa\u3011repeated block\n"
        "\u3010\u672a\u89e3\u51b3\u3011repeated tail"
    )
    cleaned = _dedupe_contract_lines(body)
    assert cleaned.count("\u3010\u4ea7\u51fa\u3011") == 1
    assert cleaned.count("\u3010\u672a\u89e3\u51b3\u3011") == 1
    assert "first block" in cleaned and "first tail" in cleaned
    assert "已通过分层核验" in cleaned
