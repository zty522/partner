"""Path-precedence tests for the partner -> cf-gate adapter.

These tests use fake ``cf`` packages so they never depend on the host having
``~/cf-gate`` or an installed package, and they prove the adapter never inlines
verdict logic and never silently succeeds when cf-gate is missing.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from partner.evolution import cfgate_adapter as cf


def _make_pkg(root: Path, version: str, tag: str) -> Path:
    """Create a fake cf-gate root whose verdict reports ``fake:<tag>``."""

    package = root / "cf"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (package / "verdict.py").write_text(
        "def evaluate(contract, arm_results):\n"
        "    return {'verdict': 'supported', 'reason': 'fake:" + tag + "',\n"
        "            'effect': {'tag': '" + tag + "'}, 'dirty_arm': False,\n"
        "            'dirty_arms': {}, 'checks': {}}\n"
        "def dirty_arm_details(contract, arm_results):\n"
        "    return {'dirty_arms': {}, 'out_of_scope': {}}\n",
        encoding="utf-8",
    )
    (package / "contract.py").write_text(
        "def require_valid(contract):\n    return dict(contract)\n", encoding="utf-8"
    )
    return root


@pytest.fixture(autouse=True)
def _isolated_adapter(monkeypatch, tmp_path):
    """Clear cf modules/env and point the adapter at an isolated fake home/repo."""

    old_path = list(sys.path)
    old_modules = {k: v for k, v in sys.modules.items() if k == "cf" or k.startswith("cf.")}
    for name in list(old_modules):
        sys.modules.pop(name, None)
    for name in ("CFGATE_ROOT", "PARTNER_CFGATE_ROOT", "PARTNER_CFGATE_CONFIG",
                 "PARTNER_CFGATE_CLI", "PARTNER_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cf, "_home_dir", lambda: tmp_path / "home")
    monkeypatch.setattr(cf, "_repo_root", lambda: tmp_path / "repo")
    monkeypatch.setattr(cf.shutil, "which", lambda _name: None)
    yield
    sys.path[:] = old_path
    for name in [n for n in list(sys.modules) if n == "cf" or n.startswith("cf.")]:
        sys.modules.pop(name, None)
    sys.modules.update(old_modules)


def test_installed_package_preferred_over_legacy_home(monkeypatch, tmp_path):
    legacy = _make_pkg(tmp_path / "home" / "cf-gate", "0.0.legacy", "legacy")
    installed = _make_pkg(tmp_path / "site-packages", "0.1.0", "installed")
    monkeypatch.syspath_prepend(str(installed))

    source = cf.resolve_cf_source()
    assert source["available"] is True
    assert source["source"] == "installed"
    assert Path(source["root"]) == installed.resolve()
    assert source["version"] == "0.1.0"
    assert cf.find_cf_root() == installed.resolve()
    assert cf.cf_available() is True
    out = cf.evaluate_verdict({"claim_id": "c"}, {"A": {}})
    assert out["verdict"] == "supported" and out["reason"] == "fake:installed"
    assert legacy != installed


def test_partner_root_env_beats_cfgate_root_and_installed(monkeypatch, tmp_path):
    installed = _make_pkg(tmp_path / "site-packages", "0.1.0", "installed")
    monkeypatch.syspath_prepend(str(installed))
    configured = _make_pkg(tmp_path / "configured", "0.2.0", "configured")
    legacy_env = _make_pkg(tmp_path / "legacy-env", "0.3.0", "legacy-env")
    monkeypatch.setenv("CFGATE_ROOT", str(legacy_env))
    monkeypatch.setenv("PARTNER_CFGATE_ROOT", str(configured))

    source = cf.resolve_cf_source()
    assert source["source"] == "env:PARTNER_CFGATE_ROOT"
    assert Path(source["root"]) == configured.resolve()
    assert cf.evaluate_verdict({}, {})["reason"] == "fake:configured"


def test_cfgate_root_env_beats_installed_and_reports_source(monkeypatch, tmp_path):
    installed = _make_pkg(tmp_path / "site-packages", "0.1.0", "installed")
    monkeypatch.syspath_prepend(str(installed))
    configured = _make_pkg(tmp_path / "legacy-env", "0.3.0", "legacy-env")
    monkeypatch.setenv("CFGATE_ROOT", str(configured))

    source = cf.resolve_cf_source()
    assert source["source"] == "env:CFGATE_ROOT"
    assert Path(source["root"]) == configured.resolve()
    assert cf.evaluate_verdict({}, {})["reason"] == "fake:legacy-env"
    assert cf.validate_contract({"claim_id": "c"}) == {"claim_id": "c"}


def test_config_file_root_preferred_over_installed(monkeypatch, tmp_path):
    installed = _make_pkg(tmp_path / "site-packages", "0.1.0", "installed")
    monkeypatch.syspath_prepend(str(installed))
    configured = _make_pkg(tmp_path / "from-config", "0.4.0", "config")
    config = tmp_path / "cfg.json"
    config.write_text(json.dumps({"root": str(configured)}), encoding="utf-8")
    monkeypatch.setenv("PARTNER_CFGATE_CONFIG", str(config))

    source = cf.resolve_cf_source()
    assert source["source"] == f"config:{config}"
    assert Path(source["root"]) == configured.resolve()
    assert cf.evaluate_verdict({}, {})["reason"] == "fake:config"


def test_workspace_config_root_is_read(monkeypatch, tmp_path):
    configured = _make_pkg(tmp_path / "ws-pkg", "0.5.0", "wsconfig")
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    (ws / "config" / "cfgate.json").write_text(json.dumps({"cf_root": str(configured)}), encoding="utf-8")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(ws))

    source = cf.resolve_cf_source()
    assert source["available"] is True
    assert source["source"] == f"config:{ws / 'config' / 'cfgate.json'}"
    assert Path(source["root"]) == configured.resolve()
    assert cf.evaluate_verdict({}, {})["reason"] == "fake:wsconfig"


def test_legacy_home_fallback_when_nothing_installed(monkeypatch, tmp_path):
    legacy = _make_pkg(tmp_path / "home" / "cf-gate", "0.0.legacy", "legacy")
    monkeypatch.setattr(cf, "_probe_importable_cf", lambda: None)

    source = cf.resolve_cf_source()
    assert source["available"] is True
    assert source["source"] == "legacy-home"
    assert Path(source["root"]) == legacy.resolve()
    assert cf.evaluate_verdict({}, {})["reason"] == "fake:legacy"


def test_invalid_partner_root_is_strict_unavailable_not_silent_fallback(monkeypatch, tmp_path):
    _make_pkg(tmp_path / "home" / "cf-gate", "0.0.legacy", "legacy")
    installed = _make_pkg(tmp_path / "site-packages", "0.1.0", "installed")
    monkeypatch.syspath_prepend(str(installed))
    monkeypatch.setenv("PARTNER_CFGATE_ROOT", str(tmp_path / "missing-root"))

    source = cf.resolve_cf_source()
    assert source["available"] is False
    assert source["source"] == "unavailable"
    assert "PARTNER_CFGATE_ROOT" in source["reason"]
    assert cf.cf_available() is False
    out = cf.evaluate_verdict({}, {})
    assert out["verdict"] == "inconclusive" and "cf-gate package unavailable" in out["reason"]
    with pytest.raises(RuntimeError, match="cf-gate package unavailable"):
        cf.validate_contract({"claim_id": "c"})


def test_missing_everything_is_explicitly_unavailable(monkeypatch):
    monkeypatch.setattr(cf, "_probe_importable_cf", lambda: None)
    monkeypatch.setattr(cf, "find_cf_cli", lambda: None)

    source = cf.resolve_cf_source()
    assert source["available"] is False
    assert source["source"] == "unavailable"
    assert "no importable cf-gate package" in source["reason"]
    assert source["candidates"], "diagnostics should list every candidate tried"
    assert cf.find_cf_root() is None
    assert cf.cf_source()["available"] is False
    assert cf.cf_available() is False

    out = cf.evaluate_verdict({"claim_id": "c"}, {"A": {}})
    assert out["verdict"] == "inconclusive"
    assert "cf-gate package unavailable" in out["reason"]
    assert out["effect"] == {}
    with pytest.raises(RuntimeError, match="cf-gate package unavailable"):
        cf.validate_contract({"claim_id": "c"})
    assert cf.dirty_arm_details({}, {}) == {}


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell shim for the sibling interpreter")
def test_cf_cli_on_path_resolves_installed_package(monkeypatch, tmp_path):
    _make_pkg(tmp_path / "home" / "cf-gate", "0.0.legacy", "legacy")
    cli_pkg = _make_pkg(tmp_path / "cli-site", "0.6.0", "cli")
    bin_dir = tmp_path / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    cli = bin_dir / "cf"
    cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cli.chmod(0o755)
    sibling = bin_dir / "python"
    sibling.write_text(
        f'#!/bin/sh\nPYTHONPATH="{cli_pkg}" exec "{sys.executable}" "$@"\n', encoding="utf-8"
    )
    sibling.chmod(0o755)
    monkeypatch.setattr(cf, "_probe_importable_cf", lambda: None)
    monkeypatch.setenv("PARTNER_CFGATE_CLI", str(cli))

    source = cf.resolve_cf_source()
    assert source["available"] is True
    assert source["source"] == "installed-cli"
    assert Path(source["root"]) == cli_pkg.resolve()
    assert source["version"] == "0.6.0"
    assert Path(source["cli"]) == cli.resolve()
    assert cf.evaluate_verdict({}, {})["reason"] == "fake:cli"


def test_eval_platform_boundary_reports_resolved_source(monkeypatch, tmp_path):
    configured = _make_pkg(tmp_path / "cfg-pkg", "0.7.0", "eval")
    monkeypatch.setenv("PARTNER_CFGATE_ROOT", str(configured))
    pytest.importorskip("partner.eval_platform.cfgate")
    from partner.eval_platform.cfgate import evidence_boundary

    info = evidence_boundary()
    assert info["available"] is True
    assert info["cf_gate_source"] == "env:PARTNER_CFGATE_ROOT"
    assert Path(info["cf_gate_root"]) == configured.resolve()
    assert info["cf_gate_version"] == "0.7.0"
    assert info["root_configured_via_env"] is True
    assert info["root_configured_via_config"] is False
    assert info["delegates_to"] == "cf.verdict.evaluate"
    assert info["rules_inlined"] is False
    assert info["reason"] == ""


def test_eval_platform_boundary_unavailable_is_explicit(monkeypatch):
    monkeypatch.setattr(cf, "_probe_importable_cf", lambda: None)
    monkeypatch.setattr(cf, "find_cf_cli", lambda: None)
    pytest.importorskip("partner.eval_platform.cfgate")
    from partner.eval_platform.cfgate import evidence_boundary

    info = evidence_boundary()
    assert info["available"] is False
    assert info["cf_gate_source"] == "unavailable"
    assert "cf-gate package unavailable" in info["reason"]
    assert info["root_configured_via_env"] is False
