"""Declarative composition: profile + patch layers + plugin rows + isolate + HMR."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.boot.composition import Composition, CompositionError

PLUGIN_SRC = '''
ORDER = []
class _Plugin:
    def __init__(self, config):
        self.config = dict(config or {})
        self.name = str(self.config.get("name") or "p")
        self.started = False
    def start(self):
        self.started = True
        ORDER.append(self.name)
        return {"started": self.name}
    def stop(self):
        self.started = False
    def health(self):
        return {"status": "ok" if self.started else "stopped", "name": self.name}
    def describe(self):
        return {"name": self.name, "started": self.started, "config": self.config}
def build(config):
    return _Plugin(config)
def boom(config):
    raise RuntimeError("kaboom")
def fake_run(*args, **kwargs):
    return {"ok": True, "source": "composition"}
'''

HMR_SRC = '''
VERSION = 1
class _Plugin:
    def start(self):
        return {"started": True}
    def describe(self):
        return {"version": VERSION}
    def health(self):
        return {"status": "ok"}
def build(config):
    return _Plugin()
'''


def _write_module(tmp_path: Path, name: str, source: str) -> Path:
    path = tmp_path / f"{name}.py"
    path.write_text(source, encoding="utf-8")
    return path


def _profile(tmp_path: Path, rows, layers=None) -> Path:
    path = tmp_path / "composition.json"
    data = {"profile": "test", "plugins": rows}
    if layers is not None:
        (tmp_path / "patch.json").write_text(json.dumps({"patch": layers}), encoding="utf-8")
        data["layers"] = ["patch.json"]
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _row(row_id, module, *, config=None, factory="build", inject=(), isolate=False,
         disabled=False, provides=None):
    return {"id": row_id, "name": row_id, "module": module,
            "factory": factory, "config": config or {},
            "inject": list(inject), "isolate": isolate, "disabled": disabled,
            "provides": provides or {}}


def test_profile_and_patch_layers(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    _write_module(tmp_path, "plug_a", PLUGIN_SRC)
    _write_module(tmp_path, "plug_b", PLUGIN_SRC)
    layers = [
        {"op": "replace", "id": "a", "set": {"config": {"name": "renamed"}}},
        {"op": "insert", "after": "a", "plugin": _row("c", "plug_b", config={"name": "c"})},
        {"op": "disable", "id": "b"},
        {"op": "group", "name": "providers", "ids": ["a", "c"]},
    ]
    profile = _profile(tmp_path, [
        _row("a", "plug_a", config={"name": "a"}),
        _row("b", "plug_b"),
    ], layers)
    composition = Composition.load(profile)
    assert [row.id for row in composition.rows] == ["a", "c", "b"]
    assert composition.rows[0].config == {"name": "renamed"}
    assert composition.rows[2].disabled is True
    assert {"name": "providers", "ids": ["a", "c"]} in composition.groups
    assert len(composition.applied_layers) == 4


def test_lifecycle_inject_order_and_isolate(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    module_a = _write_module(tmp_path, "plug_a", PLUGIN_SRC)
    module_b = _write_module(tmp_path, "plug_b", PLUGIN_SRC)
    profile = _profile(tmp_path, [
        _row("base", "plug_a", config={"name": "base"}),
        _row("dependent", "plug_b", config={"name": "dependent"}, inject=["base"]),
        _row("bad", "plug_a", factory="boom", isolate=True),
    ])
    composition = Composition.load(profile)
    snapshot = composition.start()
    statuses = {row["id"]: row["status"] for row in snapshot["rows"]}
    assert statuses == {"base": "started", "dependent": "started", "bad": "failed"}
    assert composition._states["bad"]["error"].startswith("RuntimeError")
    import plug_a
    import plug_b

    assert plug_a.ORDER == ["base"]
    assert plug_b.ORDER == ["dependent"]
    composition.stop()


def test_isolate_false_aborts_start(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    _write_module(tmp_path, "plug_a", PLUGIN_SRC)
    profile = _profile(tmp_path, [_row("bad", "plug_a", factory="boom", isolate=False)])
    composition = Composition.load(profile)
    with pytest.raises(RuntimeError):
        composition.start()


def test_hmr_reloads_only_changed_row(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    _write_module(tmp_path, "plug_hmr", HMR_SRC)
    _write_module(tmp_path, "plug_a", PLUGIN_SRC)
    profile = _profile(tmp_path, [
        _row("hmr", "plug_hmr"),
        _row("other", "plug_a", config={"name": "other"}),
    ])
    composition = Composition.load(profile)
    composition.start()
    assert composition.snapshot()["rows"][0]["describe"]["version"] == 1

    import time

    time.sleep(0.02)
    (tmp_path / "plug_hmr.py").write_text(HMR_SRC.replace("VERSION = 1", "VERSION = 2"),
                                        encoding="utf-8")
    report = composition.reload()
    assert report["reloaded"] == ["hmr"]
    assert report["errors"] == []
    assert composition.snapshot()["rows"][0]["describe"]["version"] == 2
    # unchanged row is not restarted
    assert "other" not in report["reloaded"]
    composition.stop()


def test_provides_are_bound_into_providers(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    _write_module(tmp_path, "plug_a", PLUGIN_SRC)
    profile = _profile(tmp_path, [_row(
        "provider", "plug_a",
        provides={"eval_task": {"run": "plug_a:fake_run"}})])
    composition = Composition.load(profile)
    composition.start()
    providers = {}
    bound = composition.bind_into(providers)
    assert bound == ["eval_task"]
    assert providers["eval_task"]["run"]() == {"ok": True, "source": "composition"}
    composition.stop()


def test_composer_installs_declarative_composition(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    _write_module(tmp_path, "plug_a", PLUGIN_SRC)
    profile = _profile(tmp_path, [_row(
        "provider", "plug_a",
        provides={"eval_task": {"run": "plug_a:fake_run"}})])
    from partner.boot import composer

    monkeypatch.setenv("PARTNER_COMPOSITION", str(profile))
    try:
        composer.install(force=True)
        runtime = composer.composition_runtime()
        assert runtime is not None
        assert runtime.snapshot()["rows"][0]["status"] == "started"
        from partner.kernel import ports

        assert ports.provider("eval_task")["run"]() == {"ok": True, "source": "composition"}
    finally:
        monkeypatch.delenv("PARTNER_COMPOSITION", raising=False)
        runtime = composer.composition_runtime()
        if runtime is not None:
            runtime.stop()
        composer.install(force=True)
