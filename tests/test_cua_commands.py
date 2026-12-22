"""Freefall-style CUA command grammar: parsing, validation, mapping, streaming."""
from __future__ import annotations

import pytest

from partner.cua import commands
from partner.cua.commands import (
    COMMAND_NAMES,
    GUIDE_ALLOWED_COMMANDS,
    MAX_LINE_CHARS,
    MUTATING,
    LineParser,
    parse_key_combo,
    parse_line,
    parse_lines,
    require_command,
)


def _cmd(line, **kwargs):
    parsed = parse_line(line, **kwargs)
    assert parsed.kind == "command", f"{line!r} -> {parsed.kind}: {parsed.error or parsed.prose}"
    return parsed.command


# ---------------------------------------------------------------------------
# valid commands
# ---------------------------------------------------------------------------


def test_pointer_commands_parse():
    click = _cmd("click 10 20")
    assert click.name == "click"
    assert click.args == {"x": 10, "y": 20, "button": "left", "count": 1}
    assert _cmd("click 10 20 right x2").args == {"x": 10, "y": 20, "button": "right", "count": 2}
    assert _cmd("double 5 6").args == {"x": 5, "y": 6}
    assert _cmd("drag 1 2 3 4").args == {"x1": 1, "y1": 2, "x2": 3, "y2": 4}
    assert _cmd("scroll 10 20 -1 -120").args == {"x": 10, "y": 20, "dx": -1, "dy": -120}
    assert _cmd("move 7 8").args == {"x": 7, "y": 8}
    assert _cmd("inspect 10 20 300 400").args == {"x": 10, "y": 20, "w": 300, "h": 400}
    assert _cmd("screenshot").args == {"window": False}
    assert _cmd("screenshot window").args == {"window": True}


def test_input_and_control_commands_parse():
    assert _cmd('type "hello world"').args == {"text": "hello world"}
    assert _cmd("press ctrl+shift+t").args["key"] == "ctrl+shift+t"
    assert _cmd("key enter").args["key"] == "enter"
    assert _cmd("paste").name == "paste"
    assert _cmd("wait 500").args == {"ms": 500}
    assert _cmd('say "hi"').args == {"text": "hi"}
    assert _cmd('note "remember this"').args == {"text": "remember this"}
    assert _cmd('done "finished"').args == {"text": "finished"}
    assert _cmd('open "excel"').args == {"text": "excel"}
    assert _cmd('point "Click here"').args == {"label": "Click here"}
    assert _cmd('point 10 20 "target"').args == {"x": 10, "y": 20, "label": "target"}
    assert _cmd("clear").name == "clear"
    assert _cmd('task add "do the thing"').args == {"op": "add", "text": "do the thing"}
    assert _cmd("task done 2").args == {"op": "done", "id": 2}
    assert _cmd('app "excel"').args == {"app": "excel"}
    assert _cmd("use notepad").args == {"app": "notepad"}


def test_aliases_parse_to_canonical_commands():
    assert _cmd("doubleclick 1 2").name == "double"
    assert _cmd("dblclick 1 2").name == "double"
    right = _cmd("rightclick 3 4")
    assert right.name == "click" and right.args["button"] == "right"
    assert _cmd("hover 1 2").name == "move"
    assert _cmd("mouse_move 1 2").name == "move"
    assert _cmd("sleep 250").name == "wait"
    assert _cmd("finish \"done\"").name == "done"
    assert _cmd("write \"text\"").name == "type"
    assert _cmd("launch \"excel\"").name == "open"


# ---------------------------------------------------------------------------
# lenient parsing
# ---------------------------------------------------------------------------


def test_lenient_bullets_numbering_backticks_and_call_style():
    for line in (
        "click 10 20",
        "- click 10 20",
        "* click 10 20",
        "1. click 10 20",
        "2) click 10 20",
        "> click 10 20",
        "`click 10 20`",
        "click(10, 20)",
        "click 10, 20",
        "click 10，20",
    ):
        cmd = _cmd(line)
        assert cmd.name == "click" and (cmd.args["x"], cmd.args["y"]) == (10, 20), line


def test_smart_quotes_and_escapes():
    assert _cmd("say “你好”").args["text"] == "你好"
    assert _cmd('say "he said \\"hi\\""').args["text"] == 'he said "hi"'
    assert _cmd('type "line1\\nline2"').args["text"] == "line1\nline2"
    assert _cmd("say 'single quoted'").args["text"] == "single quoted"


def test_unquoted_string_argument_is_accepted():
    assert _cmd("type hello").args["text"] == "hello"
    assert _cmd('say: hi').args["text"] == "hi"


def test_prose_is_collected_not_an_error():
    parsed = parse_line("I will click the button now")
    assert parsed.kind == "prose" and parsed.command is None and parsed.error == ""
    assert parsed.prose == "I will click the button now"
    # A capitalised verb sentence is prose, not a malformed command.
    assert parse_line("Click the Apply button").kind == "prose"
    assert parse_line("Move the mouse to the File menu").kind == "prose"
    assert parse_line("Wait for the page to load").kind == "prose"
    # Pure words without a verb are prose.
    assert parse_line("hello world").kind == "prose"


def test_comments_and_blank_lines():
    assert parse_line("").kind == "blank"
    assert parse_line("   ").kind == "blank"
    assert parse_line("// a comment").kind == "comment"
    assert parse_line("# heading").kind == "comment"


# ---------------------------------------------------------------------------
# strict validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "frobnicate 1 2",
        "jump(3, 4)",
        'blorp "text"',
    ],
)
def test_unknown_verb_that_looks_like_a_command_is_an_error(line):
    parsed = parse_line(line)
    assert parsed.kind == "error" and "unknown command" in parsed.error


def test_unclosed_quote_is_an_error():
    parsed = parse_line('type "hello')
    assert parsed.kind == "error" and "unterminated" in parsed.error
    assert parse_line("say 'oops").kind == "error"
    assert parse_line('note "x').kind == "error"
    assert parse_line('open "excel').kind == "error"


def test_overlong_line_is_an_error():
    parsed = parse_line("click 1 2 " + "x" * (MAX_LINE_CHARS + 10))
    assert parsed.kind == "error" and "longer than" in parsed.error
    # Type text limit (still under the line cap).
    parsed = parse_line('type "' + "a" * 2500 + '"')
    assert parsed.kind == "error" and "type text longer than" in parsed.error


def test_wait_upper_bound():
    assert _cmd("wait 0").args == {"ms": 0}
    assert _cmd("wait 10000").args == {"ms": 10000}
    assert parse_line("wait 10001").kind == "error"
    assert parse_line("wait -1").kind == "error"
    assert parse_line("wait").kind == "error"
    assert parse_line("wait soon").kind == "error"


def test_bad_coordinates_are_rejected():
    for line in (
        "click -5 20",
        "click 10 -20",
        "move -1 2",
        "drag 1 2 -3 4",
        "scroll -1 0 0 10",
        "inspect -1 0 10 10",
        "click 10",              # missing y
        "click ten 20",          # non-numeric
        "move 1 2 3",            # too many
        "drag 1 2 3",            # wrong arity
        "scroll 1 2 3",          # wrong arity
        "inspect 1 2 0 4",       # non-positive W
    ):
        parsed = parse_line(line)
        assert parsed.kind == "error", f"{line!r} -> {parsed.kind}: {parsed.error or parsed.prose}"


def test_bounds_are_enforced_when_screen_size_is_known():
    assert parse_line("click 100 50", width=200, height=100).kind == "command"
    assert parse_line("click 200 50", width=200, height=100).kind == "error"
    assert parse_line("click 100 100", width=200, height=100).kind == "error"
    assert parse_line("click 100 50").kind == "command"  # no bounds given


def test_bad_key_combos_are_rejected():
    for line in ("press ctrl+", "press notakey", "press ctrl+shift", "press a+ctrl",
                 "press ctrl+ctrl+a"):
        assert parse_line(line).kind == "error", line
    assert parse_key_combo("ctrl + shift + t") == "ctrl+shift+t"
    assert parse_key_combo("Ctrl+Return") == "ctrl+enter"
    assert parse_key_combo("alt") == "alt"
    assert parse_key_combo("f5") == "f5"
    # Unknown verbs after a valid verb name still parse as key combos when valid.
    assert _cmd("press ctrl+l").args["keys"] == ["ctrl", "l"]


def test_click_options_and_count_bounds():
    assert _cmd("click 1 2 middle").args["button"] == "middle"
    assert parse_line("click 1 2 x9").kind == "error"
    assert parse_line("click 1 2 zoom").kind == "error"


def test_fixed_arity_commands_reject_extra_arguments():
    # A model that writes more tokens than the grammar accepts must get an
    # explicit rejection, not a silently truncated command.
    for line in (
        "drag 1 2 3 4 extra",
        "scroll 1 2 3 4 extra",
        "inspect 1 2 3 4 extra",
        "wait 100 200",
        "wait 1s",
    ):
        parsed = parse_line(line)
        assert parsed.kind == "error", f"{line!r} -> {parsed.kind}: {parsed.error or parsed.prose}"
    # Click accepts documented options only, but no stray numeric tokens.
    assert parse_line("click 1 2 3").kind == "error"


def test_string_argument_limits():
    assert parse_line('say ""').kind == "error"
    assert parse_line('note ""').kind == "error"
    assert parse_line('open ""').kind == "error"
    assert _cmd('done ""').args == {"text": ""}
    assert parse_line('say "' + "x" * 1500 + '"').kind == "error"
    assert parse_line("paste extra").kind == "error"
    assert parse_line("clear now").kind == "error"
    assert parse_line("screenshot sideways").kind == "error"
    assert parse_line("task frobnicate").kind == "error"
    assert parse_line("task done abc").kind == "error"


# ---------------------------------------------------------------------------
# mapping to Partner's computer_use tool
# ---------------------------------------------------------------------------


def test_to_tool_mapping_matches_partner_tool_shape():
    assert _cmd("click 10 20").to_tool() == {
        "app": "desktop", "action": "click", "params": {"x": 10, "y": 20}}
    assert _cmd("click 10 20 right x2").to_tool()["params"] == {
        "x": 10, "y": 20, "button": "right", "count": 2}
    assert _cmd("double 10 20").to_tool() == {
        "app": "desktop", "action": "click", "params": {"x": 10, "y": 20, "count": 2}}
    assert _cmd("drag 1 2 3 4").to_tool()["params"] == {"x1": 1, "y1": 2, "x2": 3, "y2": 4}
    scroll = _cmd("scroll 5 6 0 -120").to_tool()
    assert scroll["action"] == "scroll"
    assert scroll["params"]["dy"] == -120 and scroll["params"]["delta"] == -120
    assert _cmd("inspect 1 2 30 40").to_tool() == {
        "app": "desktop", "action": "screenshot",
        "params": {"region": [1, 2, 30, 40]}}
    assert _cmd("screenshot window").to_tool() == {
        "app": "desktop", "action": "screenshot", "params": {"window": True}}
    assert _cmd('type "hi"').to_tool() == {
        "app": "desktop", "action": "type", "params": {"text": "hi"}}
    assert _cmd("press ctrl+l").to_tool() == {
        "app": "desktop", "action": "key", "params": {"key": "ctrl+l"}}
    assert _cmd("paste").to_tool()["params"] == {"key": "ctrl+v"}
    assert _cmd("wait 1500").to_tool() == {
        "app": "desktop", "action": "wait", "params": {"seconds": 1.5}}
    assert _cmd("move 3 4").to_tool() == {
        "app": "desktop", "action": "move", "params": {"x": 3, "y": 4}}


def test_to_tool_app_routing_and_open_targets():
    assert _cmd("click 1 2").to_tool(app="excel")["app"] == "excel"
    assert _cmd('open "excel"').to_tool() == {
        "app": "excel", "action": "open", "params": {}}
    assert _cmd('open "C:\\\\tmp\\\\report.xlsx"').to_tool() == {
        "app": "excel", "action": "open", "params": {"path": "C:\\tmp\\report.xlsx"}}
    assert _cmd('open "C:\\\\tmp\\\\doc.docx"').to_tool()["app"] == "word"
    assert _cmd('open "C:\\\\tmp\\\\slides.pptx"').to_tool()["app"] == "powerpoint"
    assert _cmd('open "C:\\\\tmp\\\\notes.txt"').to_tool()["app"] == "notepad"
    assert _cmd('open "C:\\\\tmp\\\\archive.zip"').to_tool() == {
        "app": "local", "action": "local_open", "params": {"path": "C:\\tmp\\archive.zip"}}
    assert _cmd('open "https://example.com"').to_tool() == {
        "app": "edge", "action": "open", "params": {"path": "https://example.com"}}


def test_planner_only_commands_have_no_tool_mapping():
    for line in ('say "x"', 'note "x"', 'done "x"', 'point "x"', "clear",
                 'task add "x"', 'app "excel"'):
        assert _cmd(line).to_tool() is None, line


def test_command_sets_and_guide_subset():
    assert {"click", "type", "press", "say", "done", "open", "point"} <= COMMAND_NAMES
    assert COMMAND_NAMES >= set(GUIDE_ALLOWED_COMMANDS)
    assert GUIDE_ALLOWED_COMMANDS == ("say", "note", "point", "clear", "done")
    assert {"click", "type", "press", "drag", "scroll"} <= MUTATING
    assert not ({"screenshot", "inspect", "say", "done"} & MUTATING)
    assert set(GUIDE_ALLOWED_COMMANDS) <= set(commands.COMMAND_NAMES)


# ---------------------------------------------------------------------------
# streaming parser / parse_lines
# ---------------------------------------------------------------------------


def test_parse_lines_handles_fences_and_collects_prose():
    results = parse_lines("```text\nclick 1 2\ndone \"x\"\n```\nhello there\nclick 3 4")
    kinds = [item.kind for item in results]
    assert kinds == ["command", "command", "prose", "command"]
    assert [item.command.name for item in results if item.command] == ["click", "done", "click"]


def test_line_parser_streams_command_by_command():
    parser = LineParser()
    assert parser.feed("click 1 ") == []
    out = parser.feed("2\nclick 3 4\n")
    assert [item.command.args["x"] for item in out] == [1, 3]
    assert [item.index for item in out] == [0, 1]
    assert parser.flush() == []


def test_line_parser_flushes_unterminated_final_line():
    parser = LineParser()
    assert [item.kind for item in parser.feed('done "finished"')] == []
    out = parser.flush()
    assert out and out[0].kind == "command" and out[0].command.args["text"] == "finished"


def test_line_parser_guards_runaway_line_without_newline():
    parser = LineParser()
    out = parser.feed("x" * (MAX_LINE_CHARS + 50))
    assert out and out[0].kind == "error" and "longer than" in out[0].error
    # The rest of the oversized line is dropped, and the next line parses.
    out = parser.feed("more junk\nclick 1 2\n")
    assert [item.kind for item in out] == ["command"]
    assert out[0].command.args["x"] == 1


def test_require_command_helper():
    assert require_command(parse_line("wait 5")).name == "wait"
    with pytest.raises(commands.CommandError):
        require_command(parse_line("wait nope"))
