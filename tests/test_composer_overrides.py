"""Regression (2026-12-10): declarative composer patch layer.

The composition root binds providers into kernel ports.  A JSON patch file can
re-bind individual provider entries without editing Python (profile/patch-layer
style); bad entries are skipped and the default binding stays intact.
"""
from __future__ import annotations

import json
from pathlib import Path

from partner.boot import composer
from partner.kernel import ports


def _write_patch(tmp_path: Path, payload: dict) -> Path:
    path = tmp_path / "composer_overrides.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _restore(monkeypatch) -> None:
    monkeypatch.delenv(composer.OVERRIDES_ENV, raising=False)
    composer.install(force=True)


def test_declarative_override_rebinds_one_provider_entry(tmp_path, monkeypatch):
    module = tmp_path / "fake_provider.py"
    module.write_text("def fake_run(*args, **kwargs):\n    return {'ok': True, 'source': 'patch'}\n",
                      encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    patch = _write_patch(tmp_path, {"bind": {"eval_task": {"run": "fake_provider:fake_run"}}})
    monkeypatch.setenv(composer.OVERRIDES_ENV, str(patch))
    try:
        composer.install(force=True)
        report = composer.overrides_report()
        assert report["applied"] == ["eval_task.run"]
        assert report["skipped"] == []
        assert ports.provider("eval_task")["run"]() == {"ok": True, "source": "patch"}
    finally:
        _restore(monkeypatch)
    assert ports.provider("eval_task")["run"] is not None


def test_bad_override_is_skipped_and_default_kept(tmp_path, monkeypatch):
    original = ports.provider("eval_task")["run"]
    patch = _write_patch(tmp_path, {"bind": {
        "eval_task": {"run": "module_that_does_not_exist:fn"},
        "unknown_port": {"run": "fake_provider:fake_run"},
    }})
    monkeypatch.setenv(composer.OVERRIDES_ENV, str(patch))
    try:
        composer.install(force=True)
        report = composer.overrides_report()
        assert report["applied"] == []
        assert any("module_that_does_not_exist" in row for row in report["skipped"])
        assert any("unknown port" in row for row in report["skipped"])
        assert ports.provider("eval_task")["run"] is original
    finally:
        _restore(monkeypatch)


def test_missing_override_file_is_a_noop(monkeypatch, tmp_path):
    monkeypatch.setenv(composer.OVERRIDES_ENV, str(tmp_path / "missing.json"))
    try:
        composer.install(force=True)
        report = composer.overrides_report()
        assert report["applied"] == []
        assert report["skipped"] == []
        assert report["error"] == ""
    finally:
        _restore(monkeypatch)
