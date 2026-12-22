"""Protocol-level tests for the Partner CUA MCP stdio server."""
from __future__ import annotations

import io
import json

from partner.cua.mcp_server import McpServer, serve_stdio


def test_mcp_initialize_and_tools_list(tmp_path):
    server = McpServer(tmp_path)
    init = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "partner-cua"
    listed = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    names = {tool["name"] for tool in listed["result"]["tools"]}
    assert {"cua_observe", "cua_run_task", "cua_status", "cua_cancel", "cua_approve", "cua_deny", "cua_list_actions"} <= names


def test_mcp_stdio_round_trip_uses_json_lines(tmp_path):
    requests = b"\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode(),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "cua_status", "arguments": {}}}).encode(),
    ]) + b"\n"
    stdin = io.TextIOWrapper(io.BytesIO(requests), encoding="utf-8")
    out = io.StringIO()
    serve_stdio(McpServer(tmp_path), stdin, out)
    rows = [json.loads(line) for line in out.getvalue().splitlines()]
    assert rows[0]["id"] == 1 and rows[0]["result"] == {}
    assert rows[1]["id"] == 2 and rows[1]["result"]["content"]


def test_mcp_run_task_is_explicitly_unsupported_without_entry_executor(tmp_path):
    server = McpServer(tmp_path)
    result = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "cua_run_task", "arguments": {"task": "screenshot"}}})
    assert result["error"]["data"]["code"] == "mcp_run_task_unavailable"
