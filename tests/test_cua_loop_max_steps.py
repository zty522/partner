"""CUA AgentLoop step budget, forced conclusion and entry ok semantics.

Covers the CUA path end to end:

* ``cua_max_steps`` resolves explicit > env > config > default, clamped [8, 400];
* ``chat_runner.run_agent_turn`` passes that budget only on the CUA path;
* a real CUA-configured AgentLoop that spends its whole budget on tools still
  ends with the model's tool-free final answer;
* ``entry.cua_run`` only reports ``ok`` for a ``done`` turn with real text.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.agent.loop import DEFAULT_SYSTEM_PROMPT
from partner.cua import chat_runner
from partner.cua.config import (
    DEFAULTS,
    MAX_STEPS_ENV,
    MAX_STEPS_MAX,
    MAX_STEPS_MIN,
    cua_max_steps,
    load_config,
)
from partner.events import entry as entry_events
from partner.llm.seam import LLMResponse, ToolCallRequest
from partner.session.log import SessionLog


class FakeSession:
    """Minimal session double for mocked AgentLoop / projection tests."""

    def __init__(self):
        self._events = []

    def append(self, event_type, data, *, actor="system", turn_id=None, parent_seq=None):
        self._events.append({"type": event_type, "data": data, "actor": actor, "turn_id": turn_id})
        return len(self._events)

    def events(self, *a, **kw):
        return list(self._events)


def _enable(ws: Path, **overrides):
    (ws / "config").mkdir(parents=True, exist_ok=True)
    # These tests exercise the legacy tool-calling AgentLoop path (the
    # scripted providers answer with computer_use tool_calls).  Pin the engine
    # so the freefall default in cua.json does not reroute them.
    config = {"enabled": True, "allowed_apps": ["fake"], "engine": "tool"}
    config.update(overrides)
    (ws / "config/cua.json").write_text(json.dumps(config), encoding="utf-8")


@pytest.fixture(autouse=True)
def _clean_cua_env(monkeypatch):
    monkeypatch.delenv(MAX_STEPS_ENV, raising=False)
    monkeypatch.delenv("PARTNER_CUA_CONFIG", raising=False)


# ---------------------------------------------------------------------------
# 1. budget resolution
# ---------------------------------------------------------------------------


def test_defaults_declare_cua_max_steps_16():
    assert DEFAULTS["max_steps"] == 64
    assert (MAX_STEPS_MIN, MAX_STEPS_MAX) == (8, 400)


def test_cua_max_steps_precedence_and_clamp(tmp_path, monkeypatch):
    # no config, no env -> default
    assert cua_max_steps(tmp_path) == 64
    assert cua_max_steps(tmp_path, raw=12) == 12
    assert cua_max_steps(tmp_path, raw=" 12 ") == 12
    # explicit values are clamped
    assert cua_max_steps(tmp_path, raw=1) == 8
    assert cua_max_steps(tmp_path, raw=0) == 8
    assert cua_max_steps(tmp_path, raw=500) == 400
    # explicit raw wins over env and config
    _enable(tmp_path, max_steps=20)
    monkeypatch.setenv(MAX_STEPS_ENV, "24")
    assert cua_max_steps(tmp_path) == 24
    assert cua_max_steps(tmp_path, raw=10) == 10
    # env wins over config, and is clamped
    monkeypatch.setenv(MAX_STEPS_ENV, "5")
    assert cua_max_steps(tmp_path) == 8
    monkeypatch.setenv(MAX_STEPS_ENV, "500")
    assert cua_max_steps(tmp_path) == 400
    # invalid env falls back to config; invalid raw falls through to env/config
    monkeypatch.setenv(MAX_STEPS_ENV, "invalid")
    assert cua_max_steps(tmp_path) == 20
    assert cua_max_steps(tmp_path, raw="bad") == 20
    assert cua_max_steps(tmp_path, raw=True) == 20
    # config is clamped as well
    _enable(tmp_path, max_steps=2)
    assert cua_max_steps(tmp_path) == 8
    _enable(tmp_path, max_steps=500)
    assert cua_max_steps(tmp_path) == 400


def test_cua_max_steps_invalid_values_fall_back_without_raising(tmp_path, monkeypatch):
    # malformed config file -> default
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config/cua.json").write_text("{not-json", encoding="utf-8")
    monkeypatch.setenv(MAX_STEPS_ENV, "   ")
    assert cua_max_steps(tmp_path) == 64
    # non-numeric / boolean / fractional config values -> default
    for invalid in ("abc", True, None, 12.5, [], {}):
        _enable(tmp_path, max_steps=invalid)
        assert cua_max_steps(tmp_path) == 64, invalid
    # explicit raw invalid with valid env -> env
    monkeypatch.setenv(MAX_STEPS_ENV, "18")
    assert cua_max_steps(tmp_path, raw="nope") == 18


def test_load_config_normalizes_max_steps_and_stays_backwards_compatible(tmp_path):
    # A config without max_steps still loads (backward compatible) -> default.
    _enable(tmp_path)
    assert load_config(tmp_path)["max_steps"] == 64
    _enable(tmp_path, max_steps=500)
    assert load_config(tmp_path)["max_steps"] == 400
    _enable(tmp_path, max_steps=2)
    assert load_config(tmp_path)["max_steps"] == 8
    _enable(tmp_path, max_steps="abc")
    assert load_config(tmp_path)["max_steps"] == 64
    assert load_config(tmp_path / "missing")["max_steps"] == 64


# ---------------------------------------------------------------------------
# 2. chat_runner passes the resolved budget only on the CUA path
# ---------------------------------------------------------------------------


class _FakeProvider:
    name = "fake"
    model = "fake-model"


def _capture_loop(monkeypatch):
    captured = []

    class FakeAgentLoop:
        def __init__(self, llm, tools, session, **kwargs):
            self.kwargs = dict(kwargs)
            captured.append(self)

        async def run_turn(self, user_text, *, model=""):
            return SimpleNamespace(text="ok", status="done")

    monkeypatch.setattr(chat_runner, "AgentLoop", FakeAgentLoop)
    monkeypatch.setattr(chat_runner, "build_provider", lambda *a, **k: _FakeProvider())
    return captured


@pytest.mark.parametrize(
    "config_steps, env_value, expected",
    [
        (None, None, 64),          # default
        (None, "24", 24),          # env override
        (None, "999", 400),        # env clamp high
        (None, "1", 8),            # env clamp low
        (20, None, 20),            # config fallback
        (20, "24", 24),            # env > config
        (2, None, 8),              # config clamp low
        (500, None, 400),          # config clamp high
        (None, "not-a-number", 64),  # invalid env -> default
        ("abc", None, 64),          # invalid config -> default
    ],
)
def test_run_agent_turn_passes_resolved_max_steps_to_cua_loop(
        tmp_path, monkeypatch, config_steps, env_value, expected):
    extra = {} if config_steps is None else {"max_steps": config_steps}
    _enable(tmp_path, **extra)
    if env_value is not None:
        monkeypatch.setenv(MAX_STEPS_ENV, env_value)
    captured = _capture_loop(monkeypatch)
    result = chat_runner.run_agent_turn(
        FakeSession(), tmp_path, "fake", "帮我创建一个文件", model="fake-model", cua=True)
    assert result.status == "done"
    assert len(captured) == 1
    kwargs = captured[0].kwargs
    assert kwargs["max_steps"] == expected
    assert kwargs["system_prompt"] == chat_runner.CUA_SYSTEM_PROMPT
    assert kwargs["max_tokens"] == 4096


def test_non_cua_turn_keeps_default_max_steps_and_prompt(tmp_path, monkeypatch):
    # CUA budget config must not leak into the ordinary agent path.
    _enable(tmp_path, max_steps=20)
    monkeypatch.setenv(MAX_STEPS_ENV, "30")
    captured = _capture_loop(monkeypatch)
    chat_runner.run_agent_turn(
        FakeSession(), tmp_path, "fake", "你好", model="fake-model", cua=False)
    kwargs = captured[0].kwargs
    assert kwargs["max_steps"] == 8
    assert kwargs["system_prompt"] == DEFAULT_SYSTEM_PROMPT
    assert kwargs["max_tokens"] == 2048


def test_cua_request_with_cua_disabled_keeps_default_max_steps(tmp_path, monkeypatch):
    # No cua.json -> CUA disabled -> behaves like the ordinary path (8 steps).
    monkeypatch.setenv(MAX_STEPS_ENV, "30")
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config/cua.json").write_text(
        json.dumps({"enabled": False}), encoding="utf-8")
    captured = _capture_loop(monkeypatch)
    chat_runner.run_agent_turn(
        FakeSession(), tmp_path, "fake", "帮我创建文件", model="fake-model", cua=True)
    kwargs = captured[0].kwargs
    assert kwargs["max_steps"] == 8
    assert kwargs["system_prompt"] == DEFAULT_SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# 3. an exhausted CUA loop still produces a final answer
# ---------------------------------------------------------------------------


class _ExhaustedProvider:
    """Use one fs_list tool per step, then answer the forced tool-free call."""

    name = "fake"
    model = "fake-model"

    def __init__(self, steps: int, final: str):
        self.steps = steps
        self.final = final
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append({"messages": copy.deepcopy(list(messages)), **kwargs})
        if len(self.calls) <= self.steps:
            return LLMResponse(content="", tool_calls=[ToolCallRequest(
                call_id=f"call_{len(self.calls)}", name="fs_list", arguments={"path": "."})])
        return LLMResponse(content=self.final)


def test_cua_agent_loop_exhausts_16_steps_then_forces_final_answer(tmp_path, monkeypatch):
    _enable(tmp_path, max_steps=16)
    final = "已完成：列出了工作区目录 16 次；尚未创建用户要求的文件。"
    provider = _ExhaustedProvider(steps=16, final=final)
    monkeypatch.setattr(chat_runner, "build_provider", lambda *a, **k: provider)
    session = SessionLog.create(tmp_path, title="cua-max-steps", model="fake-model")
    result = chat_runner.run_agent_turn(
        session, tmp_path, "fake", "帮我创建一个文件", model="fake-model", cua=True)
    assert result.status == "done"
    assert result.text == final
    assert result.error == ""
    assert len(result.steps) == 16 and len(result.tool_calls) == 16
    assert len(provider.calls) == 17
    forced = provider.calls[-1]
    assert forced["tools"] is None
    assert forced["purpose"] == "agent_turn"
    assert forced["messages"][-1]["role"] == "user"
    assert "上限（16 步）" in forced["messages"][-1]["content"]



class _SlowToolHelper:
    """Fake tool registry used by the wall-clock budget test."""

    def describe(self):
        return [{"name": "fs_list", "description": "x", "parameters": {"type": "object"}}]

    async def call(self, call):
        return SimpleNamespace(ok=True, error="", content=[{"type": "text", "text": "ok"}], meta={})


class _SlowToolProvider:
    """Always asks for a tool after sleeping, until a tool-free call arrives."""

    name = "fake"
    model = "fake-model"

    def __init__(self, final: str):
        self.final = final
        self.calls = 0

    async def chat(self, messages, **kwargs):
        import asyncio as _asyncio

        self.calls += 1
        await _asyncio.sleep(0.06)
        if kwargs.get("tools"):
            return LLMResponse(content="", tool_calls=[ToolCallRequest(
                call_id=f"c{self.calls}", name="fs_list", arguments={"path": "."})])
        return LLMResponse(content=self.final)


def test_agent_loop_wall_clock_budget_forces_final_answer():
    """A long turn stops by wall clock (not a hard step cut) with a conclusion."""
    import asyncio

    from partner.agent.loop import AgentLoop

    async def _run():
        provider = _SlowToolProvider("时间到：已看完全天消息。")
        loop = AgentLoop(provider, _SlowToolHelper(), FakeSession(),
                         max_steps=200, max_seconds=0.05)
        return await loop.run_turn("看看微信", model="fake-model"), provider

    result, provider = asyncio.run(_run())
    assert result.status == "done"
    assert result.text == "时间到：已看完全天消息。"
    assert len(result.steps) < 200
    assert provider.calls <= 4


def test_projected_answer_maps_forced_done_and_max_steps_fallback():
    from partner.cua.chat_runner import projected_answer

    session = FakeSession()
    session.append("message/user", {"message_id": "m1", "text": "hi"}, actor="user")
    session.append("message/assistant",
                   {"message_id": "m2", "text": "最终答复", "status": "done"}, actor="assistant")
    assert projected_answer(session, SimpleNamespace(text="最终答复", status="done")) == (
        "最终答复", "done")

    fallback = "已达到工具调用上限（16 步），先给出当前能确认的结论。"
    session2 = FakeSession()
    session2.append("message/user", {"message_id": "m1", "text": "hi"}, actor="user")
    session2.append("message/assistant",
                    {"message_id": "m2", "text": fallback, "status": "error"}, actor="assistant")
    assert projected_answer(session2, SimpleNamespace(text=fallback, status="max_steps")) == (
        fallback, "error")


# ---------------------------------------------------------------------------
# 4. entry.cua_run ok semantics
# ---------------------------------------------------------------------------


def _ctx(ws: Path):
    return SimpleNamespace(workspace=str(ws), job_id="job_cua_loop", instance_id="01")


def _cua_run_params():
    contract = {
        "web_session_id": "sess_web_1",
        "web_message_id": "msg_1",
        "entry_provider": "fake",
        "entry_model": "fake-model",
        "original_request": "帮我创建一个文件",
    }
    prepared = {"enabled": True, "session_id": "cua:msg_1"}
    return {
        "intent_contract": contract,
        "request": "帮我创建一个文件",
        "flow_outputs": {"understand": prepared},
    }


class _FakeCuaService:
    def __init__(self, actions=None):
        self.actions = list(actions or [])

    def list_actions(self, *, session_id="", limit=50):
        return list(self.actions)


def _patch_entry_deps(monkeypatch, run_result=None, exc=None, actions=None):
    seen = {}

    def fake_run_cua_turn(**kwargs):
        seen.update(kwargs)
        if exc is not None:
            raise exc
        return dict(run_result or {})

    monkeypatch.setattr("partner.cua.chat_runner.run_cua_turn", fake_run_cua_turn)
    monkeypatch.setattr(
        "partner.cua.service.get_cua_service",
        lambda workspace: _FakeCuaService(actions),
    )
    return seen


def test_cua_run_done_with_non_empty_answer_is_ok(tmp_path, monkeypatch):
    seen = _patch_entry_deps(
        monkeypatch,
        run_result={"text": "已完成：创建了 note.txt（5 字节），已确认内容为 hello。",
                    "status": "done", "session_id": "sess_web_1"},
        actions=[{"action_id": "a1", "status": "executed", "screenshot": {"path": "shot.png"}}],
    )
    run = entry_events.cua_run(_ctx(tmp_path), _cua_run_params())
    assert run["ok"] is True and run["status"] == "completed"
    assert run["answer"].startswith("已完成")
    assert run["error"] == ""
    assert [a["action_id"] for a in run["actions"]] == ["a1"]
    assert run["evidence_refs"] == ["shot.png"]
    # run_cua_turn receives the per-bubble CUA session and request details.
    assert seen["workspace"] == tmp_path
    assert seen["session_id"] == "sess_web_1"
    assert seen["cua_session_id"] == "cua:msg_1"
    assert seen["provider"] == "fake" and seen["model"] == "fake-model"
    assert seen["user_text"] == "帮我创建一个文件"
    # verify follows the same ok status.
    verify = entry_events.cua_verify(_ctx(tmp_path), {"flow_outputs": {"computer_use": run}})
    assert verify["ok"] is True and verify["status"] == "completed" and verify["verified"] is True


@pytest.mark.parametrize(
    "run_result, expected_answer",
    [
        ({"text": "已达到工具调用上限（16 步），先给出当前能确认的结论。",
          "status": "max_steps", "session_id": "sess_web_1"},
         "上限"),
        ({"text": "已达到工具调用上限（16 步），先给出当前能确认的结论。",
          "status": "error", "session_id": "sess_web_1"},
         "上限"),
        ({"text": "   ", "status": "done", "session_id": "sess_web_1"},
         "电脑操作没有返回可用的回答"),
        ({"text": "", "status": "error", "session_id": "sess_web_1"},
         "电脑操作没有返回可用的回答"),
    ],
)
def test_cua_run_failed_or_empty_answer_is_not_ok(tmp_path, monkeypatch, run_result, expected_answer):
    _patch_entry_deps(monkeypatch, run_result=run_result, actions=[])
    run = entry_events.cua_run(_ctx(tmp_path), _cua_run_params())
    assert run["ok"] is False
    assert run["status"] == "failed"
    assert expected_answer in run["answer"]
    verify = entry_events.cua_verify(_ctx(tmp_path), {"flow_outputs": {"computer_use": run}})
    assert verify["ok"] is False and verify["status"] == "failed" and verify["verified"] is False


def test_cua_run_exception_is_honest_failure(tmp_path, monkeypatch):
    _patch_entry_deps(monkeypatch, exc=RuntimeError("provider down"), actions=[])
    run = entry_events.cua_run(_ctx(tmp_path), _cua_run_params())
    assert run["ok"] is False and run["status"] == "failed"
    assert "执行链路出现异常" in run["answer"]
    assert "RuntimeError: provider down" in run["error"]
