"""Screenshot attach policy: only `show`-flagged screenshots reach the bubble.

2026-12-23: the planner now reads screenshots for its own eyes; the user only
wants the 1-3 screenshots that are the actual result attached to the bubble.
"""
from __future__ import annotations

from partner.cua.commands import parse_line
from partner.web import bubble_view


def _actions(*specs):
    return {"actions": list(specs)}


def _shot(action_id, *, attach=None, sha=None):
    action = {
        "action_id": action_id,
        "app": "wechat",
        "action": "screenshot",
        "status": "done",
        "screenshot_sha256": sha or f"sha-{action_id}",
        "screenshot": {"sha256": sha or f"sha-{action_id}", "bytes": 100},
        "finished_at": 1,
    }
    if attach is not None:
        action["attach"] = attach
    return action


def test_screenshot_show_parses_attach_flag():
    parsed = parse_line("screenshot show")
    assert parsed.kind == "command" and parsed.command.name == "screenshot"
    assert parsed.command.args.get("attach") is True
    tool = parsed.command.to_tool(app="wechat")
    assert tool["action"] == "screenshot" and tool["params"].get("attach") is True


def test_plain_screenshot_has_no_attach_flag():
    parsed = parse_line("screenshot")
    assert parsed.kind == "command"
    tool = parsed.command.to_tool(app="wechat")
    assert "attach" not in tool["params"]


def test_screenshot_window_show_combines_modifiers():
    parsed = parse_line("screenshot window show")
    assert parsed.kind == "command"
    tool = parsed.command.to_tool(app="wechat")
    assert tool["params"].get("window") is True
    assert tool["params"].get("attach") is True


def test_inspect_show_parses_attach_flag():
    parsed = parse_line("inspect 120 840 500 220 show")
    assert parsed.kind == "command" and parsed.command.name == "inspect"
    tool = parsed.command.to_tool(app="wechat")
    assert tool["params"]["region"] == [120, 840, 500, 220]
    assert tool["params"].get("attach") is True


def test_plain_inspect_has_no_attach_flag():
    parsed = parse_line("inspect 120 840 500 220")
    tool = parsed.command.to_tool(app="wechat")
    assert "attach" not in tool["params"]


def test_only_attached_screenshots_render_in_bubble():
    cua = _actions(_shot("act_a", attach=False), _shot("act_b", attach=True))
    images = bubble_view._collect_images([], [], cua, [])
    assert [img["url"] for img in images] == ["/api/cua/actions/act_b/screenshot?ts=sha-act_b"]
    attachments = bubble_view._cua_screenshot_attachments(cua)
    assert [a["action_id"] for a in attachments] == ["act_b"]


def test_flagged_actions_with_nothing_attached_fall_back_to_last_shot():
    cua = _actions(_shot("act_a", attach=False), _shot("act_b", attach=False))
    images = bubble_view._collect_images([], [], cua, [])
    assert [img["url"] for img in images] == ["/api/cua/actions/act_b/screenshot?ts=sha-act_b"]


def test_legacy_actions_without_flag_keep_all_screenshots():
    cua = _actions(_shot("act_a"), _shot("act_b"))
    images = bubble_view._collect_images([], [], cua, [])
    assert len(images) == 2
    attachments = bubble_view._cua_screenshot_attachments(cua)
    assert len(attachments) == 2
