"""Regression: the deep round plan must be anchored to the user's request."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import partner.events.research.supervision as sup

REQUEST = "检索并综述 2026 年 RSI（递归自我改进）在 coding agent 上的代表性工作，给出 3 条要点。"
ROUTE_STEP = "检索并综述：2026 年 RSI 在 coding agent 上的代表性工作"


def test_round_plan_prompt_carries_user_request_and_routing_plan(tmp_path: Path, monkeypatch):
    captured = {}

    def fake_call_model(ctx, *, purpose, prompt):
        captured["purpose"] = purpose
        captured["prompt"] = prompt
        plan = {
            "goal": f"围绕用户请求检索：{REQUEST}",
            "flows": [{"flow": "project_iteration", "goal": REQUEST, "acceptance": ["真实源"], "order": 1}],
            "acceptance_criteria": ["至少 3 条要点且有真实来源"],
            "stop_conditions": ["核验完成"],
            "critique": "", "exploration_plan": "RSI coding agent", "novel_approach": "",
            "deferred_questions": [], "notes_consumed": [], "expected_outputs": ["综述"],
        }
        return json.dumps(plan, ensure_ascii=False), {"model_calls": 1}

    monkeypatch.setattr(sup, "call_model", fake_call_model)
    ctx = SimpleNamespace(workspace=str(tmp_path), request="")
    params = {
        "round": 1,
        "mode": "manual_stable",
        "request": REQUEST,
        "intent_contract": {
            "request": REQUEST,
            "profile": "deep",
            "precomputed_plan": [ROUTE_STEP],
        },
    }
    result = sup.round_plan(ctx, params)

    prompt = captured["prompt"]
    assert REQUEST in prompt
    assert ROUTE_STEP in prompt
    assert "唯一目标锚点" in prompt
    assert "禁止把历史反思" in prompt

    plan = result["semantic_output"]
    assert plan["user_request"] == REQUEST
    assert plan["route_plan"] == [ROUTE_STEP]
    persisted = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
    assert persisted["user_request"] == REQUEST


def test_quick_profile_skips_the_anchor_prompt(tmp_path: Path, monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("quick profile must not call the round-plan model")

    monkeypatch.setattr(sup, "call_model", boom)
    ctx = SimpleNamespace(workspace=str(tmp_path), request="")
    params = {"round": 1, "request": "读取根目录", "profile": "quick",
              "intent_contract": {"request": "读取根目录", "profile": "quick"}}
    result = sup.round_plan(ctx, params)
    assert result["semantic_output"]["model_usage"]["model_calls"] == 0


def test_round_plan_uses_contract_round_for_continuation(tmp_path, monkeypatch):
    captured = {}

    def fake_call_model(ctx, *, purpose, prompt):
        captured["prompt"] = prompt
        return json.dumps({"goal": "第二轮", "flows": [{"flow": "project_iteration",
                                                      "goal": "g", "acceptance": ["a"]}],
                           "acceptance_criteria": ["a"]}, ensure_ascii=False), {"model_calls": 1}

    monkeypatch.setattr(sup, "call_model", fake_call_model)
    ctx = SimpleNamespace(workspace=str(tmp_path), request="")
    result = sup.round_plan(ctx, {
        "mode": "project_iteration",
        "request": REQUEST,
        "intent_contract": {"request": REQUEST, "profile": "deep", "round": 2,
                            "precomputed_plan": [ROUTE_STEP]},
    })
    assert result["semantic_output"]["round"] == 2
    assert Path(result["path"]).name == "round_002.json"
    assert "第二轮" in captured["prompt"] or REQUEST in captured["prompt"]


def test_notes_scope_blocks_cross_project_evidence():
    from partner.events.research.supervision import _note_in_scope

    allowed = {"job_current", "job_prev"}
    assert _note_in_scope({"evidence_refs": []}, allowed) is True
    assert _note_in_scope({"evidence_refs": ["/ws/state/job_prev/source.json"]}, allowed) is True
    assert _note_in_scope({"evidence_refs": ["/ws/state/job_other/source.json"]}, allowed) is False
