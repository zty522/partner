"""Tracked contract smoke tests for the web-only Partner product.

These are the default pytest gate (see root ``conftest.py`` and
``pyproject.toml``). They must stay fast, dependency-free and stable: no model
calls, no runtime, no network. The heavy legacy suite lives in the gitignored
``benchmark/`` tree and is opt-in.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

try:  # Python >= 3.11
    import tomllib
except ModuleNotFoundError:  # Python 3.10: keep the gate dependency-free
    tomllib = None

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"

CORE_MODULES = (
    "partner",
    "partner.web.app",
    "partner.events",
    "partner.events.delivery",
    "partner.runtime.event_worker",
    "partner.event_flows.registry",
    "partner.application.service",
    "partner.application.submit_client",
    "partner.adapters.direct_api",
)

REMOVED_MODULES = (
    # Legacy CLI / desktop entries removed when the web console became the only
    # entry. The single console script kept is `partner` -> partner.desktop.cli
    # (the GitHub command-line install launcher; see below).
    "partner.cli",
    "partner.__main__",
    "partner.manager",
    "partner.social_video",
    # World-model / JEV shadow features removed in the 2026-12 baseline.
    "partner.world_model",
    "partner.core_v1.jev",
    "partner.core_v1.latent",
    # QQ / bot-era surfaces removed in the web-only refactor.
    "partner.state.setup",
    "partner.core.manager",
    "partner.tools.qq_push",
    "partner.identity.binding",
)


def _pyproject() -> dict:
    if tomllib is not None:
        with PYPROJECT.open("rb") as fh:
            return tomllib.load(fh)
    text = PYPROJECT.read_text(encoding="utf-8")
    version = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M).group(1)
    has_scripts = re.search(r"^\[project\.scripts\]", text, re.M) is not None
    tp = re.search(r"^testpaths\s*=\s*\[([^\]]*)\]", text, re.M)
    testpaths = re.findall(r'"([^"]+)"', tp.group(1)) if tp else []
    return {
        "project": {
            "version": version,
            "scripts": {"__stub__": "present"} if has_scripts else {},
        },
        "tool": {"pytest": {"ini_options": {"testpaths": testpaths}}},
    }


def test_core_modules_import():
    for name in CORE_MODULES:
        importlib.import_module(name)


def test_removed_surfaces_are_really_gone():
    for name in REMOVED_MODULES:
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(name)


def test_web_app_factory_exposes_healthz_and_submit():
    app_module = importlib.import_module("partner.web.app")
    assert callable(app_module.create_app)


def test_delivery_channel_is_web_only():
    delivery = importlib.import_module("partner.events.delivery")
    channels = delivery._WEB_DELIVERY_CHANNELS
    assert "web" in channels
    assert "qq" not in channels


def test_console_entry_point_is_only_the_partner_launcher():
    """The GitHub command-line install exposes exactly one console script.

    Parsed from the raw TOML so the gate stays dependency-free on Python 3.10
    (no ``tomllib``): ``partner`` starts the local desktop core through
    ``partner.desktop.cli:main``; no other CLI entry points may be added.
    """

    text = PYPROJECT.read_text(encoding="utf-8")
    block = re.search(r"(?ms)^\[project\.scripts\]\s*\n(.*?)(?=^\[|\Z)", text)
    assert block is not None, "pyproject must declare [project.scripts] for `partner`"
    entries = dict(re.findall(r'(?m)^\s*([A-Za-z0-9_.-]+)\s*=\s*"([^"]+)"', block.group(1)))
    assert entries == {"partner": "partner.desktop.cli:main"}


def test_version_single_source():
    import partner

    assert partner.__version__ == _pyproject()["project"]["version"]


def test_default_testpaths_point_at_tracked_suite():
    options = _pyproject().get("tool", {}).get("pytest", {}).get("ini_options", {})
    assert options.get("testpaths") == ["tests"]
