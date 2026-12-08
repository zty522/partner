"""Kernel storage facade: no import-time index dependency, overridable providers."""
from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path

import pytest

from partner.kernel import storage

REPO = Path(__file__).resolve().parents[1]
KERNEL_STORAGE = REPO / "partner" / "kernel" / "storage.py"


def test_storage_module_has_no_partner_imports_at_module_level():
    tree = ast.parse(KERNEL_STORAGE.read_text(encoding="utf-8"))
    offenders = []
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            targets = [node.module]
        for target in targets:
            if target == "partner" or target.startswith("partner."):
                offenders.append((node.lineno, target))
    assert offenders == [], f"module-level partner imports in kernel/storage.py: {offenders}"


def test_bind_overrides_provider_and_unbind_restores(monkeypatch):
    calls = {}

    def fake_job_records(workspace, **kwargs):
        calls["workspace"] = workspace
        calls["kwargs"] = kwargs
        return [{"job_id": "job_test"}]

    storage.bind("job_records", fake_job_records)
    try:
        assert storage.job_records("/tmp/ws", limit=3) == [{"job_id": "job_test"}]
        assert calls == {"workspace": "/tmp/ws", "kwargs": {"limit": 3}}
    finally:
        storage.unbind("job_records")
    assert "job_records" not in storage.BINDINGS


def test_related_jobs_and_job_repository_are_forwarded(monkeypatch):
    seen = {}

    class FakeRepo:
        def get_record(self, job_id):
            return {"job_id": job_id}

    def fake_related(workspace, root_event_id, **kwargs):
        seen["related"] = (workspace, root_event_id, kwargs)
        return [{"job_id": "job_1"}]

    storage.bind("related_jobs", fake_related)
    storage.bind("job_repository_init", lambda workspace: FakeRepo())
    try:
        assert storage.related_jobs("/tmp/ws", "evt_1") == [{"job_id": "job_1"}]
        assert seen["related"] == ("/tmp/ws", "evt_1", {})
        assert storage.job_repository("/tmp/ws").get_record("job_x") == {"job_id": "job_x"}
    finally:
        storage.unbind()
    assert storage.BINDINGS == {}


def test_install_worker_patches_calls_bound_hooks():
    called = []
    storage.bind("install_ledger_patch", lambda: called.append("ledger"))
    storage.bind("install_worker_patch", lambda: called.append("worker"))
    try:
        storage.install_worker_patches()
    finally:
        storage.unbind()
    assert called == ["ledger", "worker"]


def test_kernel_runtime_modules_no_longer_import_partner_index():
    offenders = []
    for path in sorted((REPO / "partner" / "runtime").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("from partner.index") or stripped.startswith("import partner.index"):
                offenders.append(f"{path.name}:{lineno}: {stripped}")
    assert offenders == [], offenders


def test_defaults_require_composition_root_install(monkeypatch):
    from partner.boot.composer import install

    storage.unbind()
    storage._DEFAULTS = None
    with pytest.raises(RuntimeError):
        storage._defaults()
    install(force=True)
    first = storage._defaults()
    second = storage._defaults()
    assert first is second
    assert {
        "job_repository_init",
        "connect_existing",
        "ResourceCatalog",
        "job_records",
        "related_jobs",
        "register_runtime",
        "build_jobrecord",
        "install_ledger_patch",
        "install_worker_patch",
    } <= set(first)
