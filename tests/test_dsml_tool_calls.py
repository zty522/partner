"""Regression: native DSML tool markup becomes bounded shell commands."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from partner.runtime.action_execution import _dsml_calls, _dsml_to_commands  # noqa: E402

DSML = "\uff5c\uff5cDSML\uff5c\uff5c"


def test_bash_dsml_invoke_is_converted_to_a_command():
    raw = (
        f"<{DSML} calls>\n<{DSML} invoke name=\"bash\">\n"
        f"<{DSML} parameter name=\"command\">ls -1 | head -5</{DSML} parameter>\n"
        f"</{DSML} invoke>\n</{DSML} calls>"
    )
    calls = _dsml_calls(raw)
    assert calls and calls[0][0] == "bash"
    commands = _dsml_to_commands(raw, Path("/tmp"))
    assert commands == ["ls -1 | head -5"]


def test_write_file_dsml_invoke_actually_writes_the_file(tmp_path: Path):
    target = tmp_path / "review_findings.json"
    raw = (
        f"<{DSML} invoke name=\"write_file\">\n"
        f"<{DSML} parameter name=\"path\">{target}</{DSML} parameter>\n"
        f"<{DSML} parameter name=\"content\">{{\"admitted\": 0}}</{DSML} parameter>\n"
        f"</{DSML} invoke>"
    )
    commands = _dsml_to_commands(raw, tmp_path)
    assert len(commands) == 1
    result = subprocess.run(["bash", "-lc", commands[0]], cwd=str(tmp_path),
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert target.read_text(encoding="utf-8") == '{"admitted": 0}'


def test_plain_prose_yields_no_dsml_commands():
    assert _dsml_to_commands("这里只是普通文字，没有工具调用。", Path("/tmp")) == []
