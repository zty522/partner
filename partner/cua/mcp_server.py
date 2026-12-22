"""MCP stdio JSON-RPC server for Partner Computer Use (CUA).

The server intentionally exposes the durable :class:`CuaService` rather than
implementing a second action or approval store.  Action requests are manual
approval by default; callers must explicitly pass ``auto_approve`` to opt in.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping, TextIO

from .errors import CuaError
from .service import CuaService, get_cua_service

SERVER_INFO = {"name": "partner-cua", "version": "1.0"}
PROTOCOL_VERSION = "2024-11-05"


def _result(value: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "structuredContent": value}


class McpServer:
    """Small synchronous MCP server suitable for a subprocess stdio transport."""

    def __init__(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.service: CuaService = get_cua_service(self.workspace)

    def _tools(self) -> list[dict[str, Any]]:
        obj = {"type": "object"}
        return [
            {"name": "cua_status", "description": "Get CUA status.", "inputSchema": obj},
            {"name": "cua_observe", "description": "Observe status or one action.", "inputSchema": {"type": "object", "properties": {"action_id": {"type": "string"}}}},
            {"name": "cua_run_task", "description": "Run a task (unsupported in CUA MCP; use cua_request for an approved action).", "inputSchema": {"type": "object", "properties": {"task": {"type": "string"}}}},
            {"name": "cua_deny", "description": "Deny a pending CUA action.", "inputSchema": {"type": "object", "properties": {"action_id": {"type": "string"}, "reason": {"type": "string"}}, "required": ["action_id"]}},
            {"name": "cua_request", "description": "Request a CUA action; manual approval is the safe default.", "inputSchema": {"type": "object", "properties": {"call_id": {"type": "string"}, "app": {"type": "string"}, "action": {"type": "string"}, "params": {"type": "object"}, "session_id": {"type": "string"}, "timeout_seconds": {"type": "number"}, "auto_approve": {"type": "boolean", "description": "Explicitly bypass user approval (unsafe)."}, "auto_reason": {"type": "string"}}, "required": ["app", "action"]}},
            {"name": "cua_approve", "description": "Approve or deny a pending CUA action.", "inputSchema": {"type": "object", "properties": {"action_id": {"type": "string"}, "allow": {"type": "boolean"}, "reason": {"type": "string"}, "decided_by": {"type": "string"}}, "required": ["action_id", "allow"]}},
            {"name": "cua_cancel", "description": "Cancel a CUA action.", "inputSchema": {"type": "object", "properties": {"action_id": {"type": "string"}, "reason": {"type": "string"}, "actor": {"type": "string"}}, "required": ["action_id"]}},
            {"name": "cua_get_action", "description": "Get a CUA action by id.", "inputSchema": {"type": "object", "properties": {"action_id": {"type": "string"}}, "required": ["action_id"]}},
            {"name": "cua_list_actions", "description": "List CUA actions.", "inputSchema": {"type": "object", "properties": {"status": {"type": "string"}, "app": {"type": "string"}, "session_id": {"type": "string"}, "limit": {"type": "integer"}}}},
            {"name": "cua_audit", "description": "Read append-only CUA audit events.", "inputSchema": {"type": "object", "properties": {"action_id": {"type": "string"}, "limit": {"type": "integer"}}}},
        ]

    def call_tool(self, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        # Accept both the concise public names and service-shaped dotted aliases.
        name = {"cua.status": "cua_status", "cua.request_action": "cua_request",
                "cua.approve": "cua_approve", "cua.cancel": "cua_cancel",
                "cua.get_action": "cua_get_action", "cua.list_actions": "cua_list_actions",
                "cua.audit": "cua_audit", "cua.observe": "cua_observe",
                "cua.run_task": "cua_run_task", "cua.deny": "cua_deny"}.get(name, name)
        a = args if isinstance(args, Mapping) else {}
        if name == "cua_status": value = self.service.status()
        elif name == "cua_observe":
            action_id = str(a.get("action_id") or "")
            value = self.service.get_action(action_id) if action_id else self.service.status()
        elif name == "cua_run_task":
            raise CuaError("mcp_run_task_unavailable", "cua_run_task is not available; submit an approved action with cua_request", 501)
        elif name == "cua_request":
            value = self.service.request_action(call_id=str(a.get("call_id") or "mcp:" + __import__("uuid").uuid4().hex), app=str(a.get("app") or ""), action=str(a.get("action") or ""), params=a.get("params") if isinstance(a.get("params"), Mapping) else {}, session_id=str(a.get("session_id") or "mcp"), timeout_seconds=a.get("timeout_seconds"), auto_approve=bool(a.get("auto_approve", False)), auto_reason=str(a.get("auto_reason") or "MCP explicit auto approval"))
        elif name == "cua_approve": value = self.service.approve(str(a.get("action_id") or ""), bool(a.get("allow")), decided_by=str(a.get("decided_by") or "mcp"), reason=str(a.get("reason") or ""))
        elif name == "cua_deny": value = self.service.approve(str(a.get("action_id") or ""), False, decided_by=str(a.get("decided_by") or "mcp"), reason=str(a.get("reason") or "denied by MCP"))
        elif name == "cua_cancel": value = self.service.cancel(str(a.get("action_id") or ""), actor=str(a.get("actor") or "mcp"), reason=str(a.get("reason") or ""))
        elif name == "cua_get_action": value = self.service.get_action(str(a.get("action_id") or ""))
        elif name == "cua_list_actions": value = self.service.list_actions(status=str(a.get("status") or ""), app=str(a.get("app") or ""), session_id=str(a.get("session_id") or ""), limit=int(a.get("limit") or 100))
        elif name == "cua_audit": value = self.service.events(action_id=str(a.get("action_id") or ""), limit=int(a.get("limit") or 100))
        else: raise CuaError("method_not_found", f"unknown tool: {name}", 404)
        return _result(value)

    def handle(self, request: Mapping[str, Any]) -> dict[str, Any] | None:
        rid = request.get("id")
        method = request.get("method")
        if method == "notifications/initialized" or (rid is None and str(method or "").startswith("notifications/")): return None
        try:
            params = request.get("params") if isinstance(request.get("params"), Mapping) else {}
            if method == "initialize": value = {"protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION), "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO}
            elif method == "ping": value = {}
            elif method == "tools/list": value = {"tools": self._tools()}
            elif method == "tools/call": value = self.call_tool(str(params.get("name") or ""), params.get("arguments") if isinstance(params.get("arguments"), Mapping) else {})
            else: raise CuaError("method_not_found", f"method not found: {method}", 404)
            return {"jsonrpc": "2.0", "id": rid, "result": value}
        except CuaError as exc:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": exc.message, "data": {"code": exc.code, "status": exc.status}}}
        except (TypeError, ValueError) as exc:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": str(exc)}}
        except Exception as exc:  # never crash the stdio loop
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}}


def serve_stdio(server: McpServer, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
    """Serve newline-delimited JSON-RPC; also accepts Content-Length framing."""
    while True:
        if hasattr(stdin, "buffer"):
            line = stdin.buffer.readline()
        else:
            line = stdin.readline()
            if isinstance(line, str):
                line = line.encode("utf-8")
        if not line: break
        if line.lower().startswith(b"content-length:"):
            try: length = int(line.split(b":", 1)[1].strip())
            except ValueError: continue
            stream = stdin.buffer if hasattr(stdin, "buffer") else stdin
            while True:
                separator = stream.readline()
                if not separator or not separator.strip():
                    break
            raw = stream.read(length)
            if isinstance(raw, str):
                raw = raw.encode("utf-8")
        else: raw = line
        try: request = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError): continue
        response = server.handle(request if isinstance(request, Mapping) else {})
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n"); stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Partner CUA MCP stdio server")
    parser.add_argument("--workspace", default=".")
    args = parser.parse_args(argv)
    serve_stdio(McpServer(args.workspace))
    return 0


__all__ = ["McpServer", "serve_stdio", "main"]

if __name__ == "__main__":  # pragma: no cover - exercised by subprocess clients
    raise SystemExit(main())
