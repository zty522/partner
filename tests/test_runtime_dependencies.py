# -*- coding: utf-8 -*-
"""Guard: runtime HTTP/image dependencies must be declared in pyproject.

The GitHub command-line install and the Windows desktop runtime use a plain
``pip install -e .``; if ``requests`` / ``httpx`` / ``pillow`` (imported on the
web boot path, evidence fetch and CUA screenshot paths) are only listed in the
desktop requirements file, the first launch fails with ModuleNotFoundError.
Regression: Windows fresh install 2026-12-18 (web_console.log: direct_api.py
import requests; later partner/learn/bdk_ocamms_promotion_guard.py imports numpy).
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _declared_dependencies() -> set[str]:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    block = text.split("dependencies = [", 1)[1].split("]", 1)[0]
    names: set[str] = set()
    for line in block.splitlines():
        line = line.strip().rstrip(",")
        if not line or line.startswith("#"):
            continue
        line = line.strip('"').strip("'")
        name = re.split(r"[<>=!~;\[\s]", line, 1)[0].strip().lower()
        if name:
            names.add(name)
    return names


def test_runtime_http_and_image_dependencies_are_declared() -> None:
    deps = _declared_dependencies()
    missing = {"requests", "httpx", "pillow", "numpy"} - deps
    assert not missing, f"runtime dependencies missing from pyproject: {sorted(missing)}"


def test_core_runtime_deps_import_cleanly() -> None:
    # Importing the model adapter module does `import requests` at module level.
    import partner.adapters.direct_api as direct_api  # noqa: F401

    assert direct_api is not None
