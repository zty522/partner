"""Repository-level pytest configuration.

The tracked contract suite lives in ``tests/`` and is the default gate
(``pyproject.toml`` -> ``[tool.pytest.ini_options] testpaths``).

The legacy ``benchmark/`` suite is excluded from git (see ``.gitignore``) and is
slow/red by design; it stays opt-in:

    PARTNER_BENCHMARK=1 pytest benchmark -q
"""

from __future__ import annotations

import os

MARKERS = (
    "slow: takes longer than ~30s",
    "integration: exercises the runtime/event loop end to end",
    "requires_torch: needs the optional torch dependency",
    "requires_sklearn: needs the optional scikit-learn dependency",
    "requires_node: needs the optional node/npm toolchain",
)


def pytest_configure(config):
    for marker in MARKERS:
        config.addinivalue_line("markers", marker)


def pytest_ignore_collect(collection_path, config):
    """Ignore the gitignored legacy benchmark tree unless explicitly requested."""
    if os.environ.get("PARTNER_BENCHMARK") == "1":
        return False
    try:
        parts = collection_path.parts
    except AttributeError:  # pragma: no cover - very old pytest
        return False
    return "benchmark" in parts
