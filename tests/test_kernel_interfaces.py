# -*- coding: utf-8 -*-
"""Kernel layer contracts (Phase 1).

The kernel layer exists so that runtime/event_fabric/session/agent depend on
protocols instead of concrete capabilities.  These tests freeze that property:

* kernel modules import only the standard library;
* the KernelContext registry behaves (register/get/require/describe);
* real implementations conform structurally to the protocols;
* the agent loop no longer imports llm/tools packages.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
KERNEL_DIR = ROOT / "partner" / "kernel"


def _kernel_sources():
    return sorted(KERNEL_DIR.glob("*.py"))


def test_kernel_package_exists_with_manifest():
    assert (KERNEL_DIR / "manifest.json").is_file()
    assert (KERNEL_DIR / "README.md").is_file()
    manifest = json.loads((KERNEL_DIR / "manifest.json").read_text(encoding="utf-8"))
    for key in ("name", "version", "kind", "summary", "api_version", "entrypoint"):
        assert key in manifest, f"kernel manifest missing {key}"
    assert manifest["api_version"] == 1


def _import_targets(node):
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        return [node.module] if (node.level == 0 and node.module) else []
    return []


def test_kernel_imports_are_dependency_free():
    """Kernel modules must not import a partner package at module level.

    The single documented exception is the deferred provider import inside
    ``partner/kernel/storage.py``: the storage facade asks the capability layer
    for its provider only when first used, via ``partner.index.kernel_bridge``.
    """
    module_level = []
    deferred = set()
    for path in _kernel_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            for target in _import_targets(node):
                if target == "partner" or target.startswith("partner."):
                    module_level.append(f"{path.name}:{node.lineno} {target}")
        for node in ast.walk(tree):
            if node in tree.body:
                continue
            for target in _import_targets(node):
                if target == "partner" or target.startswith("partner."):
                    deferred.add((path.name, target))
    assert not module_level, "kernel modules must stay dependency-free: " + "; ".join(module_level)
    assert deferred == {("ports.py", "partner.boot.composer"), ("storage.py", "partner.boot.composer")}, deferred


def test_kernel_context_register_get_require():
    from partner.kernel import DuplicateServiceError, KernelContext, MissingServiceError

    ctx = KernelContext(settings={"env": "test"})
    assert ctx.settings == {"env": "test"}
    service = object()
    ctx.register("llm", service, version="2")
    assert ctx.get("llm") is service
    assert ctx.require("llm") is service
    assert ctx.has("llm") and not ctx.has("tools")
    assert ctx.get("tools", "fallback") == "fallback"
    with pytest.raises(MissingServiceError):
        ctx.require("tools")
    with pytest.raises(DuplicateServiceError):
        ctx.register("llm", object())
    ctx.register("llm", service, version="3", replace=True)
    assert [entry["name"] for entry in ctx.describe()] == ["llm"]
    assert ctx.describe()[0]["version"] == "3"
    assert ctx.unregister("llm") is True
    assert ctx.unregister("llm") is False


def test_kernel_context_describe_is_machine_readable():
    from partner.kernel import KernelContext

    ctx = KernelContext()
    ctx.register("session", object())
    snapshot = ctx.snapshot()
    assert snapshot["services"][0]["name"] == "session"
    assert snapshot["services"][0]["impl"].endswith("object")
    json.dumps(snapshot)  # must be JSON serialisable


def test_session_log_conforms_to_kernel_protocol(tmp_path):
    from partner.kernel import SessionLogLike
    from partner.session.log import SessionLog

    log = SessionLog.create(str(tmp_path), title="kernel-contract")
    assert isinstance(log, SessionLogLike)


def test_tool_pipeline_and_registry_conform_to_kernel_protocols(tmp_path):
    from partner.kernel import ToolInvoker, ToolRegistryLike
    from partner.tools.pipeline import ToolPipeline
    from partner.tools.registry import ToolRegistry
    from partner.tools.builtin import register_builtin_tools

    registry = ToolRegistry()
    register_builtin_tools(registry, str(tmp_path))
    pipeline = ToolPipeline(registry)
    assert isinstance(registry, ToolRegistryLike)
    assert isinstance(pipeline, ToolInvoker)


def test_event_catalog_and_flow_registry_conform_to_kernel_protocols():
    from partner.kernel import EventCatalogLike, FlowRegistryLike
    from partner.event_fabric.catalog import build_catalog
    from partner.event_flows.registry import build_flow_registry

    assert isinstance(build_catalog(), EventCatalogLike)
    assert isinstance(build_flow_registry(""), FlowRegistryLike)


def test_llm_provider_conforms_to_kernel_protocol():
    from partner.kernel import LLMProvider
    from partner.llm.seam import OpenAICompatProvider

    provider = OpenAICompatProvider("http://127.0.0.1:9/v1", "test-key", "test-model")
    assert isinstance(provider, LLMProvider)


def test_kernel_errors_are_kernel_owned():
    from partner.kernel import KernelError, LLMError, ToolError
    from partner.llm.seam import LLMError as SeamLLMError

    assert issubclass(SeamLLMError, LLMError)
    assert issubclass(SeamLLMError, KernelError)
    assert issubclass(ToolError, KernelError)
    err = SeamLLMError("boom", code="ERR_LLM_TEST", status=500, retriable=True)
    assert err.code == "ERR_LLM_TEST" and err.status == 500 and err.retriable is True


def test_agent_loop_does_not_import_capabilities():
    """Phase 1 kernel rule: the agent loop is capability-free."""
    from partner.agent import loop as loop_module

    path = Path(loop_module.__file__)
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[:2] in (["partner", "llm"], ["partner", "tools"]):
                    bad.append(f"line {node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[:2] in (["partner", "llm"], ["partner", "tools"]):
                bad.append(f"line {node.lineno}: from {node.module}")
    assert not bad, "agent loop must use kernel interfaces: " + "; ".join(bad)


def test_agent_loop_builds_kernel_tool_calls():
    from partner.agent.loop import _make_tool_call
    from partner.kernel import ToolCall

    call = _make_tool_call("call_1", "fs_list", {"path": "."}, "turn_1")
    assert isinstance(call, ToolCall)
    assert call.call_id == "call_1" and call.name == "fs_list"
    assert call.arguments == {"path": "."} and call.turn_id == "turn_1"
