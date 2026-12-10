"""G6: profiles/bundles, golden dump-config, patch overlay, isolate boot safety."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from partner.boot.composition import (BUNDLES, Composition, CompositionError,
                                      dump_config, load_profile, profile_names)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = Path(__file__).parent / "fixtures" / "composition_web_dump.json"


def test_profiles_are_declared_with_expected_bundles_and_row_ids():
    assert set(profile_names()) >= {"web", "desktop", "remote", "headless"}
    web_rows, _, web_bundles = load_profile("web")
    assert web_bundles == ["base", "web-app"]
    ids = [row.id for row in web_rows]
    assert ids[:3] == ["base.events", "base.tools", "base.storage"]
    assert "desktop.shell" not in ids
    desktop_ids = [row.id for row in load_profile("desktop")[0]]
    assert "desktop.shell" in desktop_ids and "remote.client" not in desktop_ids
    remote_ids = [row.id for row in load_profile("remote")[0]]
    assert "remote.client" in remote_ids
    with pytest.raises(CompositionError):
        load_profile("nope")


def test_dump_config_matches_golden_and_is_deterministic():
    current = dump_config("web")
    assert json.loads(GOLDEN.read_text(encoding="utf-8")) == current
    assert dump_config("web") == current  # sorted/deterministic


def test_patch_overlay_inserts_disables_and_logs_layers(tmp_path):
    patch = {
        "patch": [
            {"op": "disable", "id": "web.console"},
            {"op": "insert", "after": "web.routes", "plugin": {
                "id": "web.extra", "name": "web extra", "module": "partner.boot.composition.markers",
                "factory": "build", "config": {"name": "web.extra"}}},
            {"op": "group", "name": "web", "ids": ["web.routes", "web.extra"]},
        ]
    }
    patch_path = tmp_path / "web.patch.json"
    patch_path.write_text(json.dumps(patch), encoding="utf-8")
    data = dump_config("web", patches=[patch_path])
    ids = [row["id"] for row in data["rows"]]
    assert "web.extra" in ids and "web.console" in ids
    assert next(row for row in data["rows"] if row["id"] == "web.console")["disabled"] is True
    assert [step["op"] for step in data["applied_layers"]] == ["disable", "insert", "group"]


def test_isolated_row_failure_does_not_block_profile_boot(tmp_path):
    layer = {"patch": [
        {"op": "insert", "after": "base.storage", "plugin": {
            "id": "base.bad", "name": "bad marker", "module": "partner.boot.composition.markers",
            "factory": "build_fail", "isolate": True}},
    ]}
    composition = Composition.load_profile("web", extra_layers=[layer])
    snapshot = composition.start()
    statuses = {row["id"]: row["status"] for row in snapshot["rows"]}
    assert statuses["base.bad"] == "failed"
    assert statuses["base.events"] == "started"
    assert statuses["web.routes"] == "started"
    composition.stop()


def test_cli_module_prints_same_config():
    result = subprocess.run([sys.executable, "-m", "partner.boot.dump_config", "--profile", "web"],
                            cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == dump_config("web")


def test_composer_can_boot_a_profile_from_env(monkeypatch):
    from partner.boot import composer

    monkeypatch.setenv("PARTNER_PROFILE", "web")
    try:
        composer.install(force=True)
        runtime = composer.composition_runtime()
        assert runtime is not None
        rows = runtime.snapshot()["rows"]
        assert rows and all(row["status"] in {"started", "disabled"} for row in rows)
    finally:
        monkeypatch.delenv("PARTNER_PROFILE", raising=False)
        runtime = composer.composition_runtime()
        if runtime is not None:
            runtime.stop()
        composer.install(force=True)
