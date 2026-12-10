"""Capability seams v2: structural protocols, provider swap, cap.* audit events."""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path

from partner.fs.seam import FileSystemPort, WorkspaceFS
from partner.llm.seam import LLMProvider
from partner.shell.seam import ShellPort, ShellResult, SubprocessShell
from partner.session.log import SessionLog
from partner.session.projection import model_messages
from partner.tools import FsReadTool, ShellExecTool, ToolCall, ToolDescriptor, ToolResult
from partner.tools.pipeline import ToolPipeline


class _FakeFS:
    root = Path("/fake")

    def __init__(self):
        self.reads = []

    def resolve(self, raw_path):
        return self.root / str(raw_path)

    def read_bytes(self, raw_path, *, max_bytes=None):
        self.reads.append(str(raw_path))
        return b"fake-data", 9, False

    def list_dir(self, raw_path):
        return []

    def exists(self, raw_path):
        return True

    def write_text(self, raw_path, content):
        return len(content)


class _FakeShell:
    def __init__(self):
        self.commands = []

    def run(self, command, *, cwd=None, timeout=120.0):
        self.commands.append(command)
        return ShellResult(command=command, returncode=0, stdout="ok", stderr="",
                           timed_out=False, elapsed_ms=0.0)


class _WriteTool:
    def __init__(self):
        self.descriptor = ToolDescriptor(
            name="fs_write", description="fake write tool for seam tests",
            inputs={"type": "object", "properties": {"path": {"type": "string"},
                                                     "content": {"type": "string"}},
                    "required": ["path", "content"], "additionalProperties": False},
            side_effects="write", requires_approval=False)

    async def execute(self, call, ctx):
        return ToolResult(call_id=call.call_id, name=call.name, ok=True,
                          content=[{"type": "text", "text": "written"}])


def _run(coro):
    return asyncio.run(coro)


def test_structural_protocols_match_default_providers(tmp_path):
    assert isinstance(WorkspaceFS(tmp_path), FileSystemPort)
    assert isinstance(SubprocessShell(tmp_path), ShellPort)

    class _Provider:
        name = "fake"

        async def chat(self, messages, **kwargs):
            raise NotImplementedError

    assert isinstance(_Provider(), LLMProvider)


def test_builtin_tools_use_injected_providers_not_direct_io(tmp_path):
    fs = _FakeFS()
    shell = _FakeShell()
    read = FsReadTool(tmp_path, fs=fs)
    result = _run(read.execute(ToolCall(call_id="c1", name="fs_read",
                                        arguments={"path": "x.txt"}), {}))
    assert result.ok is True
    assert fs.reads == ["x.txt"]

    exec_tool = ShellExecTool(tmp_path, shell=shell, fs=fs)
    result = _run(exec_tool.execute(ToolCall(call_id="c2", name="shell_exec",
                                             arguments={"command": "echo hi"}), {}))
    assert result.ok is True
    assert shell.commands == ["echo hi"]


def test_cap_events_are_audited_but_never_model_visible(tmp_path):
    log = SessionLog.create(tmp_path, title="cap")
    pipeline = ToolPipeline(_Registry([_WriteTool()]), session_log=log)
    result = _run(pipeline.call(ToolCall(
        call_id="c1", name="fs_write",
        arguments={"path": "a.txt", "content": "hello"})))
    assert result.ok is True
    events = log.events()
    types = [event["type"] for event in events]
    assert "cap/fs/write-intent" in types
    assert log.verify() is True
    history = model_messages(events)
    assert all(row["role"] in {"user", "assistant"} for row in history)
    cap_payload = next(event["data"] for event in events
                       if event["type"] == "cap/fs/write-intent")
    assert cap_payload["tool"] == "fs_write"
    assert cap_payload["path"] == "a.txt"
    assert "content" not in cap_payload


def test_llm_request_cap_event_for_job(tmp_path):
    from partner.events.cap_events import emit_llm_request
    from types import SimpleNamespace

    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_cap123456")
    assert emit_llm_request(ctx, purpose="message_compose", prompt="secret prompt") is True
    from partner.session.runlog import session_id_for_job

    log = SessionLog.open(tmp_path, session_id_for_job("job_cap123456"))
    events = log.events()
    assert any(event["type"] == "cap/llm/request" for event in events)
    data = next(event["data"] for event in events if event["type"] == "cap/llm/request")
    assert data["prompt_chars"] == len("secret prompt")
    assert "secret prompt" not in str(data)
    assert model_messages(events) == []


def test_execute_paths_do_not_import_adapters_directly():
    for rel in ("partner/events/project.py", "partner/events/_llm.py",
                "partner/runtime/action_execution.py"):
        path = Path(rel)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and str(node.module or "").startswith("partner.adapters"):
                raise AssertionError(f"{rel}: direct adapter import at line {node.lineno}")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("partner.adapters"):
                        raise AssertionError(f"{rel}: direct adapter import at line {node.lineno}")


class _Registry:
    def __init__(self, tools):
        self._tools = {tool.descriptor.name: tool for tool in tools}

    def get(self, name):
        return self._tools[name]
