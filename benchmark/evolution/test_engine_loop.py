# -*- coding: utf-8 -*-
"""Engine loop gate (autoevolution.engine_continue) contracts.

The engine gate decides whether the self-evolution engine auto-starts the
next round.  Deterministic hard gates own budgets and convergence; user
control file provides the steering wheel (stop / switch mode).
"""
import json
from pathlib import Path

import pytest


class _FakeCtx:
    def __init__(self, workspace, job_id="child_job"):
        self.workspace = workspace
        self.job_id = job_id
        self.working_dir = workspace
        self.instance_id = "01"
        self.sender_id = "SYSEVOL"


def _write_evolution(ctx, record=None, decision=None):
    evo = Path(ctx.workspace) / "state/cycles" / ctx.job_id / "evolution"
    evo.mkdir(parents=True, exist_ok=True)
    (evo / "record.json").write_text(
        json.dumps(record or {"production_effective": False, "decision": {"decision": "inconclusive"}}),
        encoding="utf-8")
    (evo / "decision.json").write_text(
        json.dumps(decision or {"decision": "inconclusive", "selected_attempt": None}),
        encoding="utf-8")


def _engine_dir(ctx, engine_id="eng_test"):
    return Path(ctx.workspace) / "state/evolution_regression/engine" / engine_id


def _run(ctx, monkeypatch, params=None, control=None, state=None, engine_id="eng_test"):
    from partner.events import autonomous_evolution as ae
    captured = {}

    def fake_submit(payload, workspace_root):
        captured["payload"] = payload
        return {"ok": True, "job_id": "job_next_round", "assigned_instance": "01"}

    monkeypatch.setattr("partner.application.submit_client.submit", fake_submit)
    edir = _engine_dir(ctx, engine_id)
    edir.mkdir(parents=True, exist_ok=True)
    if control is not None:
        (edir / "engine_control.json").write_text(json.dumps(control), encoding="utf-8")
    if state is not None:
        (edir / "engine_state.json").write_text(json.dumps(state), encoding="utf-8")
    base = {
        "intent_contract": {
            "execution_constraints": {
                "engine_id": engine_id,
                "max_rounds": (state or {}).get("max_rounds", 5),
                "engine_mode": "self_improvement", "engine_loop": True}}}
    base.update(params or {})
    out = ae.engine_continue(ctx, base)
    return out.get("semantic_output") or out, captured, edir


def test_engine_continue_first_round_submits_next(tmp_path, monkeypatch):
    ctx = _FakeCtx(str(tmp_path))
    _write_evolution(ctx)
    out, captured, edir = _run(ctx, monkeypatch)
    state = json.loads((edir / "engine_state.json").read_text())
    assert out["continue_round"] is True
    assert out["next_round_job"] == "job_next_round"
    assert state["rounds_run"] == 1
    assert state["history"][-1]["round"] == 1
    payload = captured["payload"]
    assert payload.mode == "self_improvement"
    assert payload.execution_constraints["engine_id"] == "eng_test"
    assert payload.execution_constraints["evolution_apply"] is True
    # engine rounds must be able to trigger regression again; the
    # evolution_cycle:False recursion guard belongs only to the inner
    # regression job submitted by trigger_regression.
    assert "evolution_cycle" not in payload.execution_constraints
    assert "发动机续轮 #2" in payload.message


def test_engine_continue_stops_at_budget(tmp_path, monkeypatch):
    ctx = _FakeCtx(str(tmp_path))
    _write_evolution(ctx)
    out, _, edir = _run(ctx, monkeypatch,
                        state={"rounds_run": 2, "max_rounds": 3, "mode": "self_improvement",
                               "last_promoted_round": 2, "history": [], "stopped": False})
    state = json.loads((edir / "engine_state.json").read_text())
    assert out["stopped"] is True
    assert "budget reached" in out["stop_reason"]
    assert state["rounds_run"] == 3


def test_engine_continue_convergence_stops_without_improvement(tmp_path, monkeypatch):
    ctx = _FakeCtx(str(tmp_path))
    _write_evolution(ctx)  # production_effective False, decision inconclusive
    # 2 no-improvement rounds is NOT enough anymore: the engine keeps turning
    # while gaps remain (2026-10-10, 3 consecutive rounds before stalling).
    out, _, edir = _run(ctx, monkeypatch,
                        state={"rounds_run": 1, "max_rounds": 5, "mode": "self_improvement",
                               "last_promoted_round": 0, "history": [], "stopped": False})
    state = json.loads((edir / "engine_state.json").read_text())
    assert out["stopped"] is False
    assert out["continue_round"] is True
    # 3 consecutive rounds without any promoted round => stop.
    out2, _, edir = _run(ctx, monkeypatch,
                         state={"rounds_run": 2, "max_rounds": 5, "mode": "self_improvement",
                                "last_promoted_round": 0, "history": [], "stopped": False})
    assert out2["stopped"] is True
    assert "no improvement" in out2["stop_reason"]


def test_engine_continue_promoted_round_keeps_engine_running(tmp_path, monkeypatch):
    ctx = _FakeCtx(str(tmp_path))
    _write_evolution(ctx,
                     record={"production_effective": True,
                             "decision": {"decision": "promoted"}},
                     decision={"decision": "promoted", "selected_attempt": 1})
    out, _, edir = _run(ctx, monkeypatch,
                        state={"rounds_run": 1, "max_rounds": 5, "mode": "self_improvement",
                               "last_promoted_round": 1, "history": [], "stopped": False})
    assert out["continue_round"] is True
    assert out["production_effective"] is True
    state = json.loads((edir / "engine_state.json").read_text())
    assert state["last_promoted_round"] == 2


def test_engine_continue_user_stop_overrides(tmp_path, monkeypatch):
    ctx = _FakeCtx(str(tmp_path))
    _write_evolution(ctx)
    out, _, edir = _run(ctx, monkeypatch, control={"action": "stop"})
    assert out["stopped"] is True
    assert out["stop_reason"] == "user stop"


def test_engine_continue_user_switch_mode(tmp_path, monkeypatch):
    ctx = _FakeCtx(str(tmp_path))
    _write_evolution(ctx)
    out, captured, edir = _run(ctx, monkeypatch, control={"mode": "learning_improvement"})
    assert out["continue_round"] is True
    assert out["mode"] == "learning_improvement"
    payload = captured["payload"]
    assert payload.mode == "learning_improvement"
    assert payload.execution_constraints["engine_mode"] == "learning_improvement"


def test_engine_constraints_validate_whitelist():
    """Engine-loop keys must pass the request-budget constraints validator."""
    from partner.runtime.request_budget import validate_constraints
    out = validate_constraints({
        "engine_loop": True, "engine_id": "eng_x", "engine_mode": "self_improvement",
        "engine_round": 2, "evolution_apply": True, "evolution_cycle": False,
        "max_rounds": 3, "delivery_channels": ["qq"]})
    assert out["engine_id"] == "eng_x"
    assert out["engine_loop"] is True
