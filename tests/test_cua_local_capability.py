"""Local computer capability exposed through computer_use (app=local)."""
from __future__ import annotations

import pytest

from partner.cua.chat_runner import CUA_SYSTEM_PROMPT
from partner.cua.config import (
    DEFAULT_ALLOWED_ACTIONS,
    LOCAL_ALLOWED_ACTIONS,
    DEFAULTS,
    validate_action,
)
from partner.cua.errors import CuaError
from partner.cua.tool import ComputerUseTool
from partner.routing.cua_intent import detect_cua_request


def test_local_actions_are_allowed_by_the_cua_schema():
    for action in LOCAL_ALLOWED_ACTIONS:
        assert action in DEFAULT_ALLOWED_ACTIONS
    descriptor = ComputerUseTool.descriptor
    enum = descriptor.inputs["properties"]["action"]["enum"]
    for action in LOCAL_ALLOWED_ACTIONS:
        assert action in enum
    assert "local" in descriptor.description
    assert "local_list" in descriptor.description


def test_validate_action_accepts_local_only_when_configured():
    config = dict(
        DEFAULTS,
        enabled=True,
        allowed_apps=["local"],
        allowed_actions=list(LOCAL_ALLOWED_ACTIONS),
    )
    validate_action(config, "local", "local_read", {"path": "C:/Users/x/a.txt"})
    with pytest.raises(CuaError):
        validate_action(config, "notepad", "type", {"text": "hi"})
    with pytest.raises(CuaError):
        validate_action(config, "local", "click", {})


def test_local_capability_prompt_is_visible_to_the_model():
    assert "local_list" in CUA_SYSTEM_PROMPT
    assert "local_run" in CUA_SYSTEM_PROMPT
    assert 'app="local"' in CUA_SYSTEM_PROMPT


def test_cua_intent_recognises_local_file_and_command_requests():
    for text in (
        "列出我电脑桌面上最新的 5 个文件，并读出其中一个的内容",
        "在本机创建一个文件 C:/Users/demo/Desktop/note.txt，写入 hello",
        "运行本机命令 ipconfig 并告诉我结果",
        "读取本地文件 C:/Users/demo/Desktop/todo.txt 的前 10 行",
        "帮我在我的电脑上运行一下 dir 命令",
        "please list the local files on my computer",
    ):
        assert detect_cua_request(text), text


def test_local_cues_do_not_capture_ordinary_questions():
    for text in (
        "帮我写一个递归函数",
        "解释一下什么是闭包",
        "如何用 Python 实现快速排序",
        "分析这段代码的复杂度",
        "帮我优化一下这段代码",
    ):
        assert not detect_cua_request(text), text


def test_media_actions_and_coordinate_guidance_are_exposed():
    for action in ("local_open", "local_view_image"):
        assert action in LOCAL_ALLOWED_ACTIONS
        assert action in DEFAULT_ALLOWED_ACTIONS
    descriptor = ComputerUseTool.descriptor
    enum = descriptor.inputs["properties"]["action"]["enum"]
    assert "local_open" in enum and "local_view_image" in enum
    assert "local_open" in CUA_SYSTEM_PROMPT and "local_view_image" in CUA_SYSTEM_PROMPT
    assert "原始屏幕像素" in CUA_SYSTEM_PROMPT
    assert "D:\\wechat" in CUA_SYSTEM_PROMPT
    assert "screen" in descriptor.description.lower()
