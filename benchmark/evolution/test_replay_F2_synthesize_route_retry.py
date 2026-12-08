"""REPLAY_CASE_F2 — intent_synthesize route 必须是字符串枚举.

Source contract: partner/events/interaction.py `_intent` 函数.
Pin: route must be 'direct_answer' or 'project_iteration'; other values
trigger exactly one retry, then raise ValueError.
"""
import json
import pytest
from types import SimpleNamespace
from partner.events.interaction import _intent


def _ctx(tmp_path, replies):
    """Build a minimal ctx: call_model iterates `replies`, workspace = tmp_path."""
    it = iter(replies)
    ctx = SimpleNamespace(
        workspace=str(tmp_path),
        project_id="",
        instance_id="",
        job_id="",
        event_deadline=None,
        adapter=SimpleNamespace(
            chat_once=lambda *a, **kw: next(it),
        ),
    )
    (tmp_path / "state/application/jobs").mkdir(parents=True, exist_ok=True)
    return ctx


def test_F2_string_route_direct_answer_accepted(tmp_path):
    """route='direct_answer' on first call -> no retry, model_calls=1."""
    ctx = _ctx(tmp_path, [
        json.dumps({
            "goal": "g", "constraints": [], "success_criteria": ["c"],
            "evidence_requirements": [], "route": "direct_answer",
            "warm_reply": "ok", "payload": {}, "reason": "r",
        })
    ])
    out = _intent(ctx, {"request": "ping", "upstream": {}}, "synthesize")
    assert out["ok"]
    assert out["model_calls"] == 1
    assert out["semantic_output"]["route"] == "direct_answer"


def test_F2_string_route_project_iteration_accepted(tmp_path):
    """route='project_iteration' on first call -> no retry, model_calls=1."""
    ctx = _ctx(tmp_path, [
        json.dumps({
            "goal": "g", "constraints": [], "success_criteria": ["c"],
            "evidence_requirements": [], "route": "project_iteration",
            "dispatch_target": "molecular_generation",
            "warm_reply": "ok", "payload": {}, "reason": "r",
        })
    ])
    out = _intent(ctx, {"request": "do X", "upstream": {}}, "synthesize")
    assert out["ok"]
    assert out["model_calls"] == 1
    assert out["semantic_output"]["route"] == "project_iteration"


def test_F2_list_route_triggers_retry_then_success(tmp_path):
    """route=array on first call -> 1 retry; valid string on retry -> model_calls=2."""
    ctx = _ctx(tmp_path, [
        json.dumps({
            "goal": "g", "constraints": [], "success_criteria": ["c"],
            "evidence_requirements": [], "route": ["project_iteration"],  # BAD: list
            "warm_reply": "ok", "payload": {}, "reason": "r",
        }),
        json.dumps({
            "goal": "g", "constraints": [], "success_criteria": ["c"],
            "evidence_requirements": [], "route": "project_iteration",   # GOOD after retry
            "dispatch_target": "molecular_generation",
            "warm_reply": "ok", "payload": {}, "reason": "r2",
        }),
    ])
    out = _intent(ctx, {"request": "do X", "upstream": {}}, "synthesize")
    assert out["ok"]
    assert out["model_calls"] == 2
    assert out["semantic_output"]["route"] == "project_iteration"


def test_F2_invalid_string_route_triggers_retry(tmp_path):
    """route='invalid_str' on first call -> 1 retry, valid on retry -> ok."""
    ctx = _ctx(tmp_path, [
        json.dumps({
            "goal": "g", "constraints": [], "success_criteria": ["c"],
            "evidence_requirements": [], "route": "invalid_str",  # BAD: not enum
            "warm_reply": "ok", "payload": {}, "reason": "r",
        }),
        json.dumps({
            "goal": "g", "constraints": [], "success_criteria": ["c"],
            "evidence_requirements": [], "route": "direct_answer",
            "warm_reply": "ok2", "payload": {}, "reason": "r2",
        }),
    ])
    out = _intent(ctx, {"request": "ping", "upstream": {}}, "synthesize")
    assert out["ok"]
    assert out["model_calls"] == 2


def test_F2_double_invalid_route_raises_value_error(tmp_path):
    """Both attempts invalid -> raise ValueError, not silent ok."""
    ctx = _ctx(tmp_path, [
        json.dumps({
            "goal": "g", "constraints": [], "success_criteria": ["c"],
            "evidence_requirements": [], "route": ["bad"],
            "warm_reply": "ok", "payload": {}, "reason": "r1",
        }),
        json.dumps({
            "goal": "g", "constraints": [], "success_criteria": ["c"],
            "evidence_requirements": [], "route": {"nested": "dict"},
            "warm_reply": "ok2", "payload": {}, "reason": "r2",
        }),
    ])
    with pytest.raises(ValueError, match="intent synthesize route remains invalid"):
        _intent(ctx, {"request": "ping", "upstream": {}}, "synthesize")


def test_F2_missing_route_field_raises(tmp_path):
    """route field absent -> retry, then still invalid -> raise."""
    ctx = _ctx(tmp_path, [
        json.dumps({
            "goal": "g", "constraints": [], "success_criteria": ["c"],
            "evidence_requirements": [],
            "warm_reply": "ok", "payload": {}, "reason": "r1",
        }),
        json.dumps({
            "goal": "g", "constraints": [], "success_criteria": ["c"],
            "evidence_requirements": [],
            "warm_reply": "ok2", "payload": {}, "reason": "r2",
        }),
    ])
    with pytest.raises(ValueError, match="intent synthesize route remains invalid"):
        _intent(ctx, {"request": "ping", "upstream": {}}, "synthesize")
