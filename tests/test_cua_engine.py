"""CUA engine selection: config keys, env overrides, planner/tool routing."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.cua import chat_runner
from partner.cua.config import (
    DEFAULTS,
    ENGINE_ENV,
    ENGINE_MODE_ENV,
    MAX_SECONDS_ENV,
    STREAM_ENV,
    cua_engine,
    cua_engine_mode,
    cua_max_seconds,
    cua_stream,
    load_config,
)
from partner.session.log import SessionLog


def _enable(ws: Path, **overrides):
    (ws / "config").mkdir(parents=True, exist_ok=True)
    config = {"enabled": True, "allowed_apps": ["fake"]}
    config.update(overrides)
    (ws / "config/cua.json").write_text(json.dumps(config), encoding="utf-8")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (ENGINE_ENV, ENGINE_MODE_ENV, STREAM_ENV, MAX_SECONDS_ENV,
                 "PARTNER_CUA_MAX_STEPS", "PARTNER_CUA_CONFIG"):
        monkeypatch.delenv(name, raising=False)


# ---------------------------------------------------------------------------
# config defaults / normalization / env precedence
# ---------------------------------------------------------------------------


def test_engine_defaults_are_declared():
    assert DEFAULTS["engine"] == "freefall"
    assert DEFAULTS["engine_mode"] == "drive"
    assert DEFAULTS["stream"] is True
    assert DEFAULTS["max_seconds"] == 1800.0


def test_load_config_defaults_and_normalization(tmp_path):
    _enable(tmp_path)
    cfg = load_config(tmp_path)
    assert cfg["engine"] == "freefall"
    assert cfg["engine_mode"] == "drive"
    assert cfg["stream"] is True
    assert cfg["max_seconds"] == 1800.0

    _enable(tmp_path, engine="TOOL", engine_mode="dry-run", stream="false",
            max_seconds="120")
    cfg = load_config(tmp_path)
    assert cfg["engine"] == "tool"
    assert cfg["engine_mode"] == "dry_run"
    assert cfg["stream"] is False
    assert cfg["max_seconds"] == 120.0

    # Invalid values fall back to defaults; max_seconds is clamped.
    _enable(tmp_path, engine="quantum", engine_mode="sideways", stream="maybe",
            max_seconds=-5)
    cfg = load_config(tmp_path)
    assert cfg["engine"] == "freefall"
    assert cfg["engine_mode"] == "drive"
    assert cfg["stream"] is True
    assert cfg["max_seconds"] == 1800.0
    _enable(tmp_path, max_seconds=10 ** 9)
    assert load_config(tmp_path)["max_seconds"] == 86400.0


def test_cua_engine_env_and_config_precedence(tmp_path, monkeypatch):
    assert cua_engine(tmp_path) == "freefall"
    _enable(tmp_path, engine="tool")
    assert cua_engine(tmp_path) == "tool"
    monkeypatch.setenv(ENGINE_ENV, "freefall")
    assert cua_engine(tmp_path) == "freefall"
    assert cua_engine(tmp_path, raw="tool") == "tool"  # explicit wins over env
    monkeypatch.setenv(ENGINE_ENV, "bogus")
    assert cua_engine(tmp_path) == "tool"  # invalid env falls through to config


def test_engine_mode_stream_and_seconds_resolution(tmp_path, monkeypatch):
    assert cua_engine_mode(tmp_path) == "drive"
    monkeypatch.setenv(ENGINE_MODE_ENV, "guide")
    assert cua_engine_mode(tmp_path) == "guide"
    assert cua_engine_mode(tmp_path, raw="dry_run") == "dry_run"
    monkeypatch.setenv(ENGINE_MODE_ENV, "bogus")
    assert cua_engine_mode(tmp_path) == "drive"

    assert cua_stream(tmp_path) is True
    _enable(tmp_path, stream=False)
    assert cua_stream(tmp_path) is False
    monkeypatch.setenv(STREAM_ENV, "1")
    assert cua_stream(tmp_path) is True
    assert cua_stream(tmp_path, raw=False) is False
    monkeypatch.setenv(STREAM_ENV, "nope")
    assert cua_stream(tmp_path) is False

    assert cua_max_seconds(tmp_path) == 1800.0
    _enable(tmp_path, max_seconds=90)
    assert cua_max_seconds(tmp_path) == 90.0
    monkeypatch.setenv(MAX_SECONDS_ENV, "45")
    assert cua_max_seconds(tmp_path) == 45.0
    assert cua_max_seconds(tmp_path, raw=10) == 10.0
    monkeypatch.setenv(MAX_SECONDS_ENV, "abc")
    assert cua_max_seconds(tmp_path) == 90.0


# ---------------------------------------------------------------------------
# routing
# ---------------------------------------------------------------------------


class _FakeProvider:
    name = "fake"
    model = "fake-model"


def _capture(monkeypatch):
    captured = {"planner": [], "loop": []}

    class FakePlanner:
        def __init__(self, llm, pipeline, session, **kwargs):
            self.kwargs = dict(kwargs)
            captured["planner"].append(self)

        async def run_turn(self, user_text, *, model=""):
            return SimpleNamespace(text="planned", status="done")

    class FakeAgentLoop:
        def __init__(self, llm, pipeline, session, **kwargs):
            self.kwargs = dict(kwargs)
            captured["loop"].append(self)

        async def run_turn(self, user_text, *, model=""):
            return SimpleNamespace(text="looped", status="done")

    monkeypatch.setattr(chat_runner, "FreefallPlanner", FakePlanner)
    monkeypatch.setattr(chat_runner, "AgentLoop", FakeAgentLoop)
    monkeypatch.setattr(chat_runner, "build_provider", lambda *a, **k: _FakeProvider())
    return captured


def test_default_engine_routes_every_cua_turn_to_the_planner(tmp_path, monkeypatch):
    _enable(tmp_path)
    captured = _capture(monkeypatch)
    result = chat_runner.run_agent_turn(
        SessionLog.create(tmp_path, title="engine", model="fake-model"),
        tmp_path, "fake", "帮我截图", model="fake-model", cua=True,
        cua_session_id="cua:msg_1")
    assert result.status == "done" and result.text == "planned"
    assert len(captured["planner"]) == 1 and captured["loop"] == []
    kwargs = captured["planner"][0].kwargs
    assert kwargs["mode"] == "drive"
    assert kwargs["max_steps"] == 64
    assert kwargs["max_seconds"] == 1800.0
    assert kwargs["stream"] is True
    assert kwargs["max_tokens"] == 4096
    assert kwargs["task"] == "帮我截图"
    assert kwargs["cancel_event"] is None


def test_engine_tool_keeps_the_agent_loop_path(tmp_path, monkeypatch):
    _enable(tmp_path, engine="tool")
    captured = _capture(monkeypatch)
    result = chat_runner.run_agent_turn(
        SessionLog.create(tmp_path, title="engine", model="fake-model"),
        tmp_path, "fake", "帮我截图", model="fake-model", cua=True)
    assert result.status == "done" and result.text == "looped"
    assert captured["planner"] == [] and len(captured["loop"]) == 1
    kwargs = captured["loop"][0].kwargs
    assert kwargs["system_prompt"] == chat_runner.CUA_SYSTEM_PROMPT
    assert kwargs["max_steps"] == 64 and kwargs["max_tokens"] == 4096


def test_env_overrides_engine_mode_stream_and_seconds(tmp_path, monkeypatch):
    _enable(tmp_path)
    monkeypatch.setenv(ENGINE_ENV, "tool")
    captured = _capture(monkeypatch)
    chat_runner.run_agent_turn(
        SessionLog.create(tmp_path, title="engine", model="fake-model"),
        tmp_path, "fake", "x", model="fake-model", cua=True)
    assert captured["planner"] == [] and len(captured["loop"]) == 1

    monkeypatch.setenv(ENGINE_ENV, "freefall")
    monkeypatch.setenv(ENGINE_MODE_ENV, "guide")
    monkeypatch.setenv(STREAM_ENV, "0")
    monkeypatch.setenv(MAX_SECONDS_ENV, "77")
    captured = _capture(monkeypatch)
    chat_runner.run_agent_turn(
        SessionLog.create(tmp_path, title="engine", model="fake-model"),
        tmp_path, "fake", "x", model="fake-model", cua=True)
    kwargs = captured["planner"][0].kwargs
    assert kwargs["mode"] == "guide"
    assert kwargs["stream"] is False
    assert kwargs["max_seconds"] == 77.0


def test_explicit_engine_argument_overrides_config(tmp_path, monkeypatch):
    _enable(tmp_path, engine="freefall")
    captured = _capture(monkeypatch)
    chat_runner.run_agent_turn(
        SessionLog.create(tmp_path, title="engine", model="fake-model"),
        tmp_path, "fake", "x", model="fake-model", cua=True, engine="tool")
    assert captured["planner"] == [] and len(captured["loop"]) == 1
    captured = _capture(monkeypatch)
    chat_runner.run_agent_turn(
        SessionLog.create(tmp_path, title="engine", model="fake-model"),
        tmp_path, "fake", "x", model="fake-model", cua=True, engine="freefall",
        engine_mode="dry_run", stream=False, max_seconds=5)
    kwargs = captured["planner"][0].kwargs
    assert kwargs["mode"] == "dry_run"
    assert kwargs["stream"] is False
    assert kwargs["max_seconds"] == 5.0


def test_non_cua_turns_and_disabled_cua_never_use_the_planner(tmp_path, monkeypatch):
    _enable(tmp_path)
    captured = _capture(monkeypatch)
    chat_runner.run_agent_turn(
        SessionLog.create(tmp_path, title="engine", model="fake-model"),
        tmp_path, "fake", "你好", model="fake-model", cua=False)
    assert captured["planner"] == [] and len(captured["loop"]) == 1

    _enable(tmp_path, enabled=False)
    captured = _capture(monkeypatch)
    chat_runner.run_agent_turn(
        SessionLog.create(tmp_path, title="engine", model="fake-model"),
        tmp_path, "fake", "帮我截图", model="fake-model", cua=True)
    assert captured["planner"] == [] and len(captured["loop"]) == 1


def test_run_cua_turn_accepts_the_new_engine_kwargs(tmp_path, monkeypatch):
    _enable(tmp_path, engine="tool")
    session = SessionLog.create(tmp_path, title="engine", model="fake-model")
    captured = _capture(monkeypatch)
    out = chat_runner.run_cua_turn(
        workspace=tmp_path, session_id=session.session_id, provider="fake",
        user_text="帮我截图", model="fake-model", engine="freefall",
        engine_mode="drive", stream=False, max_seconds=30)
    assert out["text"] == "planned" and out["status"] == "done"
    assert out["session_id"] == session.session_id
    assert len(captured["planner"]) == 1
    kwargs = captured["planner"][0].kwargs
    assert kwargs["stream"] is False and kwargs["max_seconds"] == 30.0


# ---------------------------------------------------------------------------
# provider streaming seam used by the planner
# ---------------------------------------------------------------------------


class _StreamResponse:
    def __init__(self, lines):
        self._lines = list(lines)
        self.closed = False

    def iter_lines(self, decode_unicode=False):
        return iter(self._lines)

    def close(self):
        self.closed = True


def test_provider_stream_chat_yields_sse_text_deltas():
    import asyncio

    from partner.llm.seam import OpenAICompatProvider, supports_streaming

    seen = {}

    def stream_transport(url, headers, payload, timeout):
        seen["url"] = url
        seen["payload"] = payload
        return _StreamResponse([
            'data: {"choices": [{"delta": {"content": "hel"}}]}',
            'data: {"choices": [{"delta": {"content": "lo"}}]}',
            ": keepalive",
            "data: [DONE]",
        ])

    provider = OpenAICompatProvider(
        "http://example.invalid/v1", "test-key", "test-model",
        stream_transport=stream_transport)
    assert supports_streaming(provider) is True

    async def collect():
        return [piece async for piece in provider.stream_chat(
            [{"role": "user", "content": "hi"}], max_tokens=8, purpose="cua_planner")]

    assert asyncio.run(collect()) == ["hel", "lo"]
    assert seen["payload"]["stream"] is True
    assert seen["payload"]["max_tokens"] == 8


def test_provider_stream_chat_falls_back_to_chat_on_connect_failure():
    import asyncio

    from partner.llm.seam import LLMError, OpenAICompatProvider

    calls = {"chat": 0}

    def stream_transport(url, headers, payload, timeout):
        raise LLMError("no sse", code="ERR_LLM_STREAM")

    def transport(url, headers, payload, timeout):
        calls["chat"] += 1
        return {"choices": [{"message": {"content": "fallback text"}}],
                "model": "test-model"}

    provider = OpenAICompatProvider(
        "http://example.invalid/v1", "test-key", "test-model",
        transport=transport, stream_transport=stream_transport)

    async def collect():
        return [piece async for piece in provider.stream_chat(
            [{"role": "user", "content": "hi"}], purpose="cua_planner")]

    assert asyncio.run(collect()) == ["fallback text"]
    assert calls["chat"] == 1


def test_provider_stream_chat_cancels_inflight_connect_without_waiting():
    import asyncio
    import threading
    import time

    from partner.llm.seam import OpenAICompatProvider

    entered = threading.Event()
    release = threading.Event()

    def stream_transport(url, headers, payload, timeout):
        entered.set()
        release.wait(5)
        return _StreamResponse([])

    provider = OpenAICompatProvider(
        "http://example.invalid/v1", "test-key", "test-model",
        stream_transport=stream_transport)

    async def collect():
        cancel = asyncio.Event()
        async def trigger():
            while not entered.is_set():
                await asyncio.sleep(0.001)
            cancel.set()
            release.set()
        trigger_task = asyncio.create_task(trigger())
        started = time.monotonic()
        pieces = [piece async for piece in provider.stream_chat(
            [{"role": "user", "content": "hi"}], cancel_event=cancel)]
        elapsed = time.monotonic() - started
        await trigger_task
        return pieces, elapsed

    try:
        pieces, elapsed = asyncio.run(collect())
    finally:
        release.set()
    assert pieces == []
    assert elapsed < 1.0


def test_supports_streaming_false_without_the_optional_method():
    from partner.llm.seam import supports_streaming

    assert supports_streaming(SimpleNamespace()) is False
