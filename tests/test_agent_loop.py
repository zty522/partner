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


def _run(loop, text="你好", **kwargs):
    return asyncio.run(loop.run_turn(text, **kwargs))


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
        for i in range(2)
    ]
    # The tool-free forced-conclusion call returns nothing (it may still ask
    # for a tool, which must be ignored) -> keep max_steps.
    llm = FakeLLM(tool_only + [LLMResponse(
        content="   ", tool_calls=[ToolCallRequest(call_id="c_forced", name="fs_list", arguments={})])])
    tools = FakeTools()
    loop = AgentLoop(llm, tools, session, max_steps=2)
    out = _run(loop)
    assert out.status == "max_steps"
    assert "上限" in out.text
    assert len(out.steps) == 2
    assert out.error == "final answer empty"
    assert len(tools.calls) == 2 and len(llm.calls) == 3
    assistant = [e for e in session.events() if e["type"] == "message/assistant"][-1]
    assert assistant["data"]["status"] == "error"
    ended = [e for e in session.events() if e["type"] == "turn/ended"][-1]
    assert ended["data"]["reason"] == "error"


def test_agent_loop_default_max_steps_stays_eight():
    loop = AgentLoop(FakeLLM([]), FakeTools(), FakeSession())
    assert loop.max_steps == 8


def test_forced_conclusion_after_max_steps_returns_done():
    session = FakeSession()
    tool_only = [
        LLMResponse(content="", tool_calls=[ToolCallRequest(call_id=f"c{i}", name="fs_list", arguments={})],
                    usage={"prompt_tokens": 5, "completion_tokens": 1})
        for i in range(3)
    ]
    final = LLMResponse(content="已完成：创建了 note.txt（12 字节），尚未验证内容。",
                        usage={"prompt_tokens": 9, "completion_tokens": 4})
    llm = FakeLLM(tool_only + [final])
    tools = FakeTools()
    loop = AgentLoop(llm, tools, session, max_steps=3)
    out = _run(loop, model="deepseek-test")
    assert out.status == "done"
    assert out.text == final.content
    assert out.error == ""
    assert len(out.steps) == 3 and len(tools.calls) == 3
    assert len(llm.calls) == 4
    forced = llm.calls[-1]
    assert forced["tools"] is None
    assert forced["purpose"] == "agent_turn"
    assert forced["model"] == "deepseek-test"
    assert forced["max_tokens"] == loop.max_tokens
    assert forced["temperature"] == loop.temperature
    assert forced["timeout"] == loop.timeout
    assert forced["messages"][-1]["role"] == "user"
    instruction = forced["messages"][-1]["content"]
    assert "上限（3 步）" in instruction and "不要再调用任何工具" in instruction
    assert "仅写已有输出能确认的" in instruction
    assert out.usage["prompt_tokens"] == 3 * 5 + 9
    assert out.usage["completion_tokens"] == 3 * 1 + 4
    assistant = [e for e in session.events() if e["type"] == "message/assistant"][-1]
    assert assistant["data"]["status"] == "done"
    assert assistant["data"]["text"] == final.content
    ended = [e for e in session.events() if e["type"] == "turn/ended"][-1]
    assert ended["data"]["reason"] == "answered"


def test_forced_conclusion_ignores_tool_calls_in_final_response():
    session = FakeSession()
    llm = FakeLLM([
        LLMResponse(content="", tool_calls=[ToolCallRequest(call_id="c1", name="fs_list", arguments={})]),
        LLMResponse(content="已执行一次列目录；结果为 a.txt。",
                    tool_calls=[ToolCallRequest(call_id="c_must_not_run", name="fs_list", arguments={})]),
    ])
    tools = FakeTools()
    loop = AgentLoop(llm, tools, session, max_steps=1)
    out = _run(loop)
    assert out.status == "done"
    assert out.text == "已执行一次列目录；结果为 a.txt。"
    assert len(out.steps) == 1 and len(tools.calls) == 1
    assert tools.calls[0].call_id == "c1"
    assert llm.calls[-1]["tools"] is None


def test_forced_conclusion_llm_error_keeps_max_steps():
    session = FakeSession()
    tool_only = [
        LLMResponse(content="", tool_calls=[ToolCallRequest(call_id=f"c{i}", name="fs_list", arguments={})])
        for i in range(2)
    ]
    llm = FakeLLM(tool_only + [LLMError("HTTP 503", code="ERR_LLM_HTTP", status=503, retriable=True)])
    tools = FakeTools()
    loop = AgentLoop(llm, tools, session, max_steps=2)
    out = _run(loop)
    assert out.status == "max_steps"
    assert "上限" in out.text
    assert out.error.startswith("final answer failed: LLMError:")
    assert "HTTP 503" in out.error
    assert len(out.steps) == 2 and len(tools.calls) == 2
    assert len(llm.calls) == 3 and llm.calls[-1]["tools"] is None
    assistant = [e for e in session.events() if e["type"] == "message/assistant"][-1]
    assert assistant["data"]["status"] == "error"
    ended = [e for e in session.events() if e["type"] == "turn/ended"][-1]
    assert ended["data"]["reason"] == "error"


def test_forced_conclusion_exception_keeps_max_steps():
    session = FakeSession()
    llm = FakeLLM([
        LLMResponse(content="", tool_calls=[ToolCallRequest(call_id="c1", name="fs_list", arguments={})]),
        RuntimeError("provider exploded"),
    ])
    tools = FakeTools()
    loop = AgentLoop(llm, tools, session, max_steps=1)
    out = _run(loop)
    assert out.status == "max_steps"
    assert "上限" in out.text
    assert out.error == "final answer failed: RuntimeError: provider exploded"
    assert len(tools.calls) == 1


def test_forced_conclusion_instruction_follows_tool_results_and_screenshots():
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
        LLMResponse(content="最终答复：已完成。"),
    ])
    tools = FakeTools({"computer_use": ImageResult(), "fs_list": FakeResult()})
    loop = AgentLoop(llm, tools, session, max_steps=1)
    out = _run(loop)
    assert out.status == "done" and out.text == "最终答复：已完成。"
    messages = llm.calls[-1]["messages"]
    last = messages[-1]
    assert last["role"] == "user" and isinstance(last["content"], str)
    assert "不要再调用任何工具" in last["content"]
    # The forced instruction must come after every tool result and after the
    # screenshot user message inserted for the tool batch.
    tool_positions = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    image_positions = [i for i, m in enumerate(messages)
                       if m.get("role") == "user" and isinstance(m.get("content"), list)]
    assert [messages[i]["tool_call_id"] for i in tool_positions] == ["c1", "c2"]
    assert len(image_positions) == 1
    assert len(messages) - 1 > max(tool_positions + image_positions)


def test_normal_early_answer_does_not_trigger_forced_conclusion():
    session = FakeSession()
    llm = FakeLLM([LLMResponse(content="直接回答。")])
    tools = FakeTools()
    loop = AgentLoop(llm, tools, session, max_steps=3)
    out = _run(loop)
    assert out.status == "done" and out.text == "直接回答。"
    assert len(llm.calls) == 1 and tools.calls == []
    assert "tools" in llm.calls[0] and llm.calls[0]["tools"] is not None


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
