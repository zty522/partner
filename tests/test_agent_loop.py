"""最小 agent loop 测试（全 fake，零网络）。"""

from __future__ import annotations

import asyncio

from partner.agent.loop import AgentLoop, TurnResult
from partner.llm.seam import LLMError, LLMResponse, ToolCallRequest


class FakeSession:
    def __init__(self):
        self._events = []

    def append(self, event_type, data, *, actor="system", turn_id=None, parent_seq=None):
        self._events.append({"type": event_type, "data": data, "actor": actor, "turn_id": turn_id})
        return len(self._events)

    def events(self, *a, **kw):
        return list(self._events)


class FakeLLM:
    name = "fake"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append({"messages": [dict(m) for m in messages], **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeResult:
    def __init__(self, ok=True, content=None, error=None):
        self.ok = ok
        self.content = content or [{"type": "text", "text": "结果"}]
        self.error = error


class FakeTools:
    def __init__(self, results=None):
        self.calls = []
        self.results = results or {}

    def describe(self):
        return [{"name": "fs_list", "description": "列目录", "input_schema": {"type": "object"}}]

    async def call(self, call):
        self.calls.append(call)
        return self.results.get(call.name, FakeResult())


def _run(loop, text="你好"):
    return asyncio.run(loop.run_turn(text))


def test_simple_answer_writes_session_events():
    session = FakeSession()
    llm = FakeLLM([LLMResponse(content="你好，我是 Partner。", usage={"prompt_tokens": 5, "completion_tokens": 3})])
    loop = AgentLoop(llm, FakeTools(), session, system_prompt="SYS", max_steps=3)
    out = _run(loop)
    assert isinstance(out, TurnResult)
    assert out.status == "done"
    assert out.text.startswith("你好")
    types = [e["type"] for e in session.events()]
    assert types[0] == "turn/started" and "message/user" in types
    assert types[-1] == "turn/ended"
    assistant = [e for e in session.events() if e["type"] == "message/assistant"][-1]
    assert assistant["data"]["status"] == "done"
    assert llm.calls[0]["messages"][0]["role"] == "system"


def test_tool_call_then_answer_records_steps():
    session = FakeSession()
    llm = FakeLLM(
        [
            LLMResponse(content="", tool_calls=[ToolCallRequest(call_id="c1", name="fs_list", arguments={"path": "."})]),
            LLMResponse(content="目录里有 2 个文件。"),
        ]
    )
    tools = FakeTools({"fs_list": FakeResult(content=[{"type": "text", "text": "a.txt\nb.txt"}])})
    loop = AgentLoop(llm, tools, session, max_steps=4)
    out = _run(loop)
    assert out.status == "done"
    assert out.text == "目录里有 2 个文件。"
    assert tools.calls and tools.calls[0].name == "fs_list"
    assert [s["tool"] for s in out.steps] == ["fs_list"]
    assert out.steps[0]["ok"] is True
    assert "a.txt" in out.steps[0]["detail"]
    # 第二轮请求里应该带上了 tool 结果消息
    second = llm.calls[1]["messages"]
    assert second[-1]["role"] == "tool"
    assert second[-1]["tool_call_id"] == "c1"


def test_llm_error_returns_error_status_without_raising():
    session = FakeSession()
    llm = FakeLLM([LLMError("HTTP 503", code="ERR_LLM_HTTP", status=503, retriable=True)])
    loop = AgentLoop(llm, FakeTools(), session, max_steps=2)
    out = _run(loop)
    assert out.status == "error"
    assert "ERR_LLM_HTTP" in out.error
    assert any(e["type"] == "error" for e in session.events())
    assert [e["type"] for e in session.events()][-1] == "turn/ended"


def test_max_steps_reports_limit():
    session = FakeSession()
    tool_only = [
        LLMResponse(content="", tool_calls=[ToolCallRequest(call_id=f"c{i}", name="fs_list", arguments={})])
        for i in range(5)
    ]
    llm = FakeLLM(tool_only + [LLMResponse(content="不该到这一步")])
    loop = AgentLoop(llm, FakeTools(), session, max_steps=2)
    out = _run(loop)
    assert out.status == "max_steps"
    assert "上限" in out.text
    assert len(out.steps) == 2


def test_tool_exception_becomes_failed_step():
    class BoomTools(FakeTools):
        async def call(self, call):
            raise RuntimeError("boom")

    session = FakeSession()
    llm = FakeLLM(
        [
            LLMResponse(content="", tool_calls=[ToolCallRequest(call_id="c1", name="fs_list", arguments={})]),
            LLMResponse(content="工具挂了，但我还能回答。"),
        ]
    )
    out = _run(AgentLoop(llm, BoomTools(), session, max_steps=3))
    assert out.status == "done"
    assert out.steps[0]["ok"] is False
    assert "ERR_TOOL_DISPATCH" in out.steps[0]["error"]


def test_multiple_tool_results_precede_screenshot_user_message():
    """Image user messages must come after every tool result in the batch."""
    session = FakeSession()

    class ImageResult(FakeResult):
        def __init__(self):
            super().__init__()
            self.meta = {"model_images": [{"type": "image_url",
                                          "image_url": {"url": "data:image/jpeg;base64,AAAA"}}]}

    llm = FakeLLM([
        LLMResponse(content="", tool_calls=[
            ToolCallRequest(call_id="c1", name="computer_use", arguments={}),
            ToolCallRequest(call_id="c2", name="fs_list", arguments={}),
        ]),
        LLMResponse(content="屏幕是白色的。"),
    ])
    tools = FakeTools({"computer_use": ImageResult(), "fs_list": FakeResult()})
    loop = AgentLoop(llm, tools, session, max_steps=4)
    out = _run(loop)
    assert out.status == "done"
    messages = llm.calls[1]["messages"]
    roles = [m.get("role") for m in messages]
    tool_positions = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    image_positions = [i for i, m in enumerate(messages)
                       if m.get("role") == "user" and isinstance(m.get("content"), list)]
    assert [messages[i]["tool_call_id"] for i in tool_positions] == ["c1", "c2"]
    assert len(image_positions) == 1 and image_positions[0] > max(tool_positions)
