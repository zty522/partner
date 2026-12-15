"""CUA intent detection is conservative; Partner self-change guard stays safe."""
from __future__ import annotations

from partner.cua.intent import detect_cua_request
from partner.web.turn import is_partner_self_change_request


def test_cua_intent_matches_explicit_desktop_actions():
    assert detect_cua_request("帮我点击桌面上的确定按钮")
    assert detect_cua_request("对 notepad 输入 hello")
    assert detect_cua_request("帮我截取一下桌面截图")
    assert detect_cua_request("please click the OK button on the desktop")


def test_cua_intent_does_not_hijack_code_or_explanations():
    assert not detect_cua_request("写一个点击按钮的代码")
    assert not detect_cua_request("解释一下鼠标事件怎么处理")
    assert not detect_cua_request("你好，今晚测试一下")
    assert not detect_cua_request("读取工作区根目录，列出前 5 个条目")


def test_partner_self_change_guard_covers_t4_request_and_production_targets():
    assert is_partner_self_change_request("请对 Partner 自身做一次自进化，优化工作台气泡呈现。")
    assert is_partner_self_change_request("修改 WorkBubble.tsx，在工作气泡里显示模型名")
    assert is_partner_self_change_request("优化 partner 的前端代码")
    assert not is_partner_self_change_request("介绍一下 WorkBubble 组件的作用")
    assert not is_partner_self_change_request("读取 WorkBubble.tsx 并解释")


def test_t3_rsi_research_is_not_a_partner_self_change():
    from partner.web.turn import is_partner_self_change_request

    t3 = ("检索并综述 2026 年 RSI（递归自我改进）在 coding agent 上的"
          "代表性工作与风险控制做法，给出 3 条要点。")
    assert is_partner_self_change_request(t3) is False
    t4 = "请对 Partner 自身做一次自进化：优化工作台气泡的呈现——显示模型名称"
    assert is_partner_self_change_request(t4) is True
