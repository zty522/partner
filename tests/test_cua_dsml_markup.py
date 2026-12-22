"""DSML tool-call markup tolerance in the CUA Freefall planner (2026-12-22).

deepseek-flash sometimes wraps a Freefall command (or the final summary) in its
native tool-call markup, e.g. ``<｜｜DSML｜｜ invoke name="inspect 0 0 200 1200``.
The parser must turn the payload into a command when possible, and the planner
must never surface raw markup as the user-facing answer.
"""
from __future__ import annotations

import os

from partner.cua import commands as cua_commands
from partner.cua.planner import _strip_markup
from partner.cua.service import _replace_with_retry

DSML_INSPECT = (
    "<\uff5c\uff5cDSML\uff5c\uff5c calls>\n"
    '<\uff5c\uff5cDSML\uff5c\uff5c invoke name="inspect 0 0 200 1200</\uff5c\uff5cDSML\uff5c\uff5c parameter>\n'
    "</\uff5c\uff5cDSML\uff5c\uff5c invoke>\n"
    "</\uff5c\uff5cDSML\uff5c\uff5c calls>"
)


def test_dsml_markup_lines_are_not_prose_and_yield_a_command() -> None:
    parsed = cua_commands.parse_lines(DSML_INSPECT)
    assert [p.kind for p in parsed] == ["command"], [p.text for p in parsed]
    cmd = parsed[0].command
    assert cmd is not None
    assert cmd.name == "inspect"
    assert cmd.args["x"] == 0 and cmd.args["y"] == 0
    assert cmd.args["w"] == 200 and cmd.args["h"] == 1200
    assert all(p.kind != "prose" for p in parsed)


def test_dsml_closing_markup_only_is_dropped() -> None:
    parsed = cua_commands.parse_lines("</\uff5c\uff5cDSML\uff5c\uff5c invoke>")
    assert parsed == []
    assert cua_commands.is_markup_line("</\uff5c\uff5cDSML\uff5c\uff5c calls>") is True
    assert cua_commands.is_markup_line("inspect 0 0 200 1200") is False


def test_dsml_parameter_payload_becomes_command() -> None:
    text = (
        '<\uff5c\uff5cDSML\uff5c\uff5c invoke name="click">'
        '<\uff5c\uff5cDSML\uff5c\uff5c parameter name="command">click 640 480</\uff5c\uff5cDSML\uff5c\uff5c parameter>'
        "</\uff5c\uff5cDSML\uff5c\uff5c invoke>"
    )
    parsed = cua_commands.parse_lines(text)
    cmds = [p.command for p in parsed if p.kind == "command" and p.command is not None]
    assert cmds, "expected at least one command from the DSML payload"
    assert any(c.name == "click" for c in cmds)
    assert all(p.kind != "prose" for p in parsed)


def test_strip_markup_removes_dsml_from_an_answer() -> None:
    text = "<\uff5c\uff5cDSML\uff5c\uff5c calls>\nsummary line here\n</\uff5c\uff5cDSML\uff5c\uff5c invoke>"
    assert _strip_markup(text) == "summary line here"
    assert _strip_markup(DSML_INSPECT) == ""
    assert _strip_markup("plain answer") == "plain answer"


def test_replace_with_retry_retries_permission_error(tmp_path, monkeypatch) -> None:
    src = tmp_path / "a.tmp"
    dst = tmp_path / "target.json"
    src.write_text("{}", encoding="utf-8")
    real = os.replace
    calls = {"n": 0}

    def flaky(a, b):  # noqa: ANN001
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError(5, "Access is denied")
        return real(a, b)

    monkeypatch.setattr("partner.cua.service.os.replace", flaky)
    _replace_with_retry(src, dst)
    assert calls["n"] == 3
    assert dst.read_text(encoding="utf-8") == "{}"


def test_replace_with_retry_gives_up_after_attempts(tmp_path, monkeypatch) -> None:
    src = tmp_path / "a.tmp"
    dst = tmp_path / "target.json"
    src.write_text("{}", encoding="utf-8")

    def always_fail(a, b):  # noqa: ANN001
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr("partner.cua.service.os.replace", always_fail)
    try:
        _replace_with_retry(src, dst, attempts=3)
    except PermissionError:
        pass
    else:  # pragma: no cover - defensive
        raise AssertionError("PermissionError should propagate after the last attempt")
