"""LLM 能力缝测试（零网络：注入 fake transport）。"""

from __future__ import annotations

import asyncio
import json

import pytest

from partner.llm import seam


def _run(coro):
    return asyncio.run(coro)


def _provider(captured, response=None, status=None):
    def transport(url, headers, payload, timeout):
        captured.append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
        if status is not None:
            raise seam.LLMError(f"HTTP {status}", code="ERR_LLM_HTTP", status=status, retriable=status >= 500)
        return response or {}

    return seam.OpenAICompatProvider(
        base_url="http://127.0.0.1:9999/v1",
        api_key="sk-test",
        model="deepseek-flash",
        name="adream",
        transport=transport,
    )


def test_url_normalisation():
    p = seam.OpenAICompatProvider("http://h:1/v1", "k", "m")
    assert p._url() == "http://h:1/v1/chat/completions"
    p2 = seam.OpenAICompatProvider("http://h:1", "k", "m")
    assert p2._url() == "http://h:1/v1/chat/completions"
    p3 = seam.OpenAICompatProvider("http://h:1/v1/chat/completions", "k", "m")
    assert p3._url() == "http://h:1/v1/chat/completions"


def test_chat_sends_messages_and_parses_content():
    captured = []
    resp = {
        "model": "deepseek-flash",
        "choices": [{"message": {"content": "你好"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2},
    }
    p = _provider(captured, resp)
    out = _run(p.chat([{"role": "user", "content": "hi"}], max_tokens=128, temperature=0.2))
    assert out.content == "你好"
    assert out.model == "deepseek-flash"
    assert out.usage["prompt_tokens"] == 10
    assert out.finish_reason == "stop"
    payload = captured[0]["payload"]
    assert payload["messages"] == [{"role": "user", "content": "hi"}]
    assert payload["max_tokens"] == 128
    assert captured[0]["headers"]["Authorization"] == "Bearer sk-test"


def test_chat_parses_tool_calls_and_forwards_tools():
    captured = []
    resp = {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {"id": "call_1", "function": {"name": "fs_list", "arguments": json.dumps({"path": "."})}}
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }
    p = _provider(captured, resp)
    tools = [{"name": "fs_list", "description": "list", "input_schema": {"type": "object"}}]
    out = _run(p.chat([{"role": "user", "content": "list"}], tools=tools))
    assert out.finish_reason == "tool_calls"
    assert out.tool_calls[0].call_id == "call_1"
    assert out.tool_calls[0].name == "fs_list"
    assert out.tool_calls[0].arguments == {"path": "."}
    sent = captured[0]["payload"]["tools"][0]
    assert sent["type"] == "function"
    assert sent["function"]["name"] == "fs_list"
    assert captured[0]["payload"]["tool_choice"] == "auto"


def test_bad_tool_arguments_are_preserved():
    resp = {"choices": [{"message": {"content": None, "tool_calls": [{"id": "c", "function": {"name": "x", "arguments": "{not json"}}]}}]}
    out = _run(_provider([], resp).chat([{"role": "user", "content": "x"}]))
    assert out.tool_calls[0].arguments == {"__raw__": "{not json"}


def test_http_error_raises_llm_error():
    p = _provider([], status=503)
    with pytest.raises(seam.LLMError) as ei:
        _run(p.chat([{"role": "user", "content": "hi"}]))
    assert ei.value.status == 503
    assert ei.value.retriable is True


def test_normalise_messages_shapes_tool_results():
    msgs = seam._normalise_messages(
        [
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "name": "fs_read", "arguments": {"path": "a"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        ]
    )
    assert msgs[0]["tool_calls"][0]["function"]["name"] == "fs_read"
    assert json.loads(msgs[0]["tool_calls"][0]["function"]["arguments"]) == {"path": "a"}
    assert msgs[1]["tool_call_id"] == "c1"


def test_seam_registry_prefers_name_then_default():
    reg = seam.SeamRegistry()
    a = seam.OpenAICompatProvider("http://a/v1", "", "m", name="a")
    d = seam.OpenAICompatProvider("http://d/v1", "", "m", name="default")
    reg.register(a)
    reg.register(d)
    assert reg.get("a") is a
    assert reg.get("missing") is d
    with pytest.raises(seam.LLMError):
        seam.SeamRegistry().get()
