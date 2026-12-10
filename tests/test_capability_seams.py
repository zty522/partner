"""Capability seams v1 (filesystem + shell).

Spec: ``docs/spec/capability_seams.md``.  These tests pin the provider
contracts and show that built-in tools consume the seams instead of calling
``subprocess``/``pathlib`` directly.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.fs import (
    ERR_FS_DENIED,
    ERR_FS_NOT_DIR,
    ERR_FS_NOT_FOUND,
    ReadOnlyFS,
    WorkspaceFS,
    describe_fs,
)
from partner.shell import (
    ERR_SHELL_DENIED,
    NullShell,
    ShellError,
    SubprocessShell,
    describe_shell,
)
from partner.tools import (
    ERR_TOOL_DENIED,
    FsListTool,
    FsReadTool,
    HttpGetTool,
    ShellExecTool,
    ToolCall,
    builtin_tools,
)


def _call(name: str, **arguments) -> ToolCall:
    return ToolCall(call_id="call-1", name=name, arguments=arguments)


def _text(result) -> str:
    return "".join(part.get("text", "") for part in result.content if part.get("type") == "text")


# ---------------------------------------------------------------------------
# FileSystem seam
# ---------------------------------------------------------------------------


def test_workspace_fs_resolves_and_contains_paths(tmp_path: Path) -> None:
    fs = WorkspaceFS(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "b.txt").write_text("hi", encoding="utf-8")

    assert fs.resolve("a/b.txt") == (tmp_path / "a" / "b.txt").resolve()
    assert fs.resolve(".") == tmp_path.resolve()
    assert fs.label((tmp_path / "a" / "b.txt").resolve()) == "a/b.txt"
    assert fs.label(tmp_path.resolve()) == "."

    for escape in ("..", "../outside.txt", "/etc/passwd", str(tmp_path.parent)):
        with pytest.raises(Exception) as excinfo:
            fs.resolve(escape)
        assert getattr(excinfo.value, "code", "") == ERR_FS_DENIED

    with pytest.raises(Exception) as invalid:
        fs.resolve(42)
    assert getattr(invalid.value, "code", "") == ERR_FS_DENIED


def test_workspace_fs_read_clipping_and_missing(tmp_path: Path) -> None:
    fs = WorkspaceFS(tmp_path)
    (tmp_path / "big.txt").write_bytes(b"x" * 50)

    data, size, clipped = fs.read_bytes("big.txt", max_bytes=10)
    assert data == b"x" * 10
    assert size == 50
    assert clipped is True

    data, size, clipped = fs.read_bytes("big.txt")
    assert (len(data), size, clipped) == (50, 50, False)

    with pytest.raises(Exception) as missing:
        fs.read_bytes("nope.txt")
    assert missing.value.code == ERR_FS_NOT_FOUND

    (tmp_path / "dir").mkdir()
    with pytest.raises(Exception) as not_dir:
        fs.read_bytes("dir")
    assert not_dir.value.code == ERR_FS_NOT_FOUND  # not a file

    with pytest.raises(Exception) as list_file:
        fs.list_dir("big.txt")
    assert list_file.value.code == ERR_FS_NOT_DIR


def test_workspace_fs_write_and_read_only_wrapper(tmp_path: Path) -> None:
    fs = WorkspaceFS(tmp_path)
    written = fs.write_text("deep/nested/out.txt", "hello")
    assert written == 5
    assert (tmp_path / "deep" / "nested" / "out.txt").read_text(encoding="utf-8") == "hello"

    ro = ReadOnlyFS(fs)
    assert (ro.read_bytes("deep/nested/out.txt")[0]) == b"hello"
    with pytest.raises(Exception) as denied:
        ro.write_text("new.txt", "nope")
    assert denied.value.code == ERR_FS_DENIED
    assert describe_fs(ro)["read_only"] is True
    assert describe_fs(fs)["provider"] == "WorkspaceFS"


def test_workspace_fs_list_dir_shape(tmp_path: Path) -> None:
    (tmp_path / "f.txt").write_text("abc", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    entries = WorkspaceFS(tmp_path).list_dir(".")
    by_name = {entry["name"]: entry for entry in entries}
    assert by_name["f.txt"]["type"] == "file"
    assert by_name["f.txt"]["size"] == 3
    assert by_name["sub"]["type"] == "dir"
    assert "mtime" in by_name["f.txt"]


# ---------------------------------------------------------------------------
# Shell seam
# ---------------------------------------------------------------------------


def test_subprocess_shell_runs_and_reports_exit_codes(tmp_path: Path) -> None:
    shell = SubprocessShell(tmp_path)
    ok = shell.run("echo hello", timeout=10)
    assert ok.ok is True
    assert "hello" in ok.stdout
    assert ok.timed_out is False

    bad = shell.run("exit 3", timeout=10)
    assert bad.ok is False
    assert bad.returncode == 3

    with pytest.raises(ShellError) as escape:
        shell.run("pwd", cwd="..", timeout=10)
    assert escape.value.code == ERR_SHELL_DENIED

    with pytest.raises(ShellError) as empty:
        shell.run("   ", timeout=10)
    assert empty.value.code == "ERR_SHELL_IO"


def test_subprocess_shell_timeout_is_structured(tmp_path: Path) -> None:
    shell = SubprocessShell(tmp_path)
    result = shell.run("sleep 5", timeout=0.3)
    assert result.timed_out is True
    assert result.returncode is None
    assert result.ok is False


def test_null_shell_denies_and_describes(tmp_path: Path) -> None:
    shell = NullShell(tmp_path)
    with pytest.raises(ShellError) as denied:
        shell.run("echo hi")
    assert denied.value.code == ERR_SHELL_DENIED
    assert describe_shell(shell)["enabled"] is False
    assert describe_shell(SubprocessShell(tmp_path))["provider"] == "SubprocessShell"


# ---------------------------------------------------------------------------
# Tools consume the seams (provider injection)
# ---------------------------------------------------------------------------


class RecordingFS(WorkspaceFS):
    """Records reads/lists so the test proves the tool used the seam."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.reads: list[str] = []

    def read_bytes(self, raw_path, *, max_bytes=None):
        self.reads.append(str(raw_path))
        return b"line1\nline2\n", 12, False


class RecordingShell(SubprocessShell):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.commands: list[str] = []

    def run(self, command, *, cwd=None, timeout=120.0):
        self.commands.append(command)
        from partner.shell import ShellResult

        return ShellResult(command=command, returncode=0, stdout="seam-ok", stderr="")


def test_fs_tools_use_injected_provider(tmp_path: Path) -> None:
    fs = RecordingFS(tmp_path)
    reader = FsReadTool(tmp_path, fs=fs)
    result = reader.run(_call("fs_read", path="whatever.txt", limit=5))
    assert result.ok is True
    assert fs.reads == ["whatever.txt"]
    assert _text(result).splitlines()[:2] == ["line1", "line2"]

    lister = FsListTool(tmp_path, fs=fs)
    listing = lister.run(_call("fs_list", path="."))
    assert listing.ok is True
    assert fs.reads == ["whatever.txt"]  # list_dir is a different seam method


def test_shell_tool_uses_injected_provider(tmp_path: Path) -> None:
    shell = RecordingShell(tmp_path)
    tool = ShellExecTool(tmp_path, shell=shell)
    result = tool.run(_call("shell_exec", command="uname -a"))
    assert result.ok is True
    payload = json.loads(_text(result))
    assert payload["stdout"] == "seam-ok"
    assert shell.commands == ["uname -a"]


def test_builtin_tools_share_injected_seams(tmp_path: Path) -> None:
    fs = RecordingFS(tmp_path)
    shell = RecordingShell(tmp_path)
    tools = builtin_tools(tmp_path, fs=fs, shell=shell)
    assert [tool.descriptor.name for tool in tools] == [
        "fs_read",
        "fs_write",
        "fs_list",
        "shell_exec",
        "http_get",
        "workflow_list",
    ]
    assert all(tool.fs is fs for tool in tools[:4])
    assert tools[3].shell is shell
    assert isinstance(tools[4], HttpGetTool)
    assert tools[5].descriptor.name == "workflow_list"


def test_tool_errors_keep_stable_codes_for_seam_failures(tmp_path: Path) -> None:
    reader = FsReadTool(tmp_path)
    with pytest.raises(Exception) as escape:
        reader.run(_call("fs_read", path="../../etc/passwd"))
    assert escape.value.code == ERR_TOOL_DENIED

    writer = FsReadTool(tmp_path)
    with pytest.raises(Exception) as missing:
        writer.run(_call("fs_read", path="nope.txt"))
    assert missing.value.code == "ERR_TOOL_INTERNAL"
