"""Kernel ports: the kernel resolves higher-layer providers through bound ports."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from partner.kernel import ports

REPO = Path(__file__).resolve().parents[1]
KERNEL_DIR = REPO / "partner" / "kernel"


def test_ports_module_has_no_module_level_partner_imports():
    tree = ast.parse((KERNEL_DIR / "ports.py").read_text(encoding="utf-8"))
    offenders = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            offenders += [a.name for a in node.names if a.name.startswith("partner")]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.startswith("partner"):
                offenders.append(node.module)
    assert offenders == []


def test_missing_port_raises_loudly():
    ports.unbind()
    with pytest.raises(ports.PortUnavailable):
        ports.provider("definitely_missing_port")


def test_composition_root_binds_every_port_and_is_idempotent():
    from partner.boot.composer import install

    ports.unbind()
    install(force=True)
    assert {"adapters", "messaging", "projects", "governance", "application", "memory"} <= set(
        ports.BINDINGS
    )
    install()  # idempotent
    # storage providers were installed too
    from partner.kernel import storage

    assert storage._defaults()["job_repository_init"]


def test_semantic_helpers_forward_to_bound_provider():
    calls = {}

    class _Adapter:
        def __init__(self, *args, **kwargs):
            calls["adapter"] = (args, kwargs)

    ports.bind("adapters", {"create_adapter": _Adapter, "DirectAdapter": _Adapter, "direct_api": object()})
    try:
        ports.create_adapter("direct", "/tmp/ws", model="m", provider="p")
        assert calls["adapter"] == (("direct", "/tmp/ws"), {"model": "m", "provider": "p"})
    finally:
        ports.unbind("adapters")


def test_kernel_has_a_single_upward_layer_edge():
    """Only the composition root may be imported by the kernel (deferred)."""
    targets = set()
    for path in KERNEL_DIR.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module.startswith("partner"):
                    targets.add(node.module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("partner"):
                        targets.add(alias.name)
    assert targets == {"partner.boot.composer"}, targets
