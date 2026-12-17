"""Project-wide pytest configuration for the tracked test gate.

Only ``tests/`` is tracked in git; the historical ``benchmark/`` suite and the
local ``docs/`` knowledge base are excluded via ``.gitignore`` and are not part
of the repository contract. Heavy or environment-dependent suites are opt-in
through the markers below.
"""

from __future__ import annotations

import os

import pytest

_MARKERS = (
    "slow: long-running test (deselect with -m 'not slow')",
    "integration: exercises external services or the full event runtime",
    "requires_torch: needs the optional torch dependency",
    "requires_sklearn: needs the optional scikit-learn dependency",
    "requires_node: needs Node.js for frontend asset checks",
)


def pytest_configure(config) -> None:
    for marker in _MARKERS:
        config.addinivalue_line("markers", marker)


@pytest.fixture(scope="session", autouse=True)
def _install_composition_root():
    """Bind kernel ports once: the kernel no longer imports the assembly layer."""
    from partner.boot.composer import ensure_installed

    ensure_installed()
    yield


def pytest_ignore_collect(collection_path, config):
    """Keep optional local suites out of default runs when present on disk."""
    path = str(collection_path)
    if os.environ.get("PARTNER_LOCAL_SUITES") == "1":
        return False
    parts = path.replace(os.sep, "/").split("/")
    return "benchmark" in parts or "docs" in parts


@pytest.fixture(autouse=True)
def _release_thread_sqlite_connections():
    """Release per-thread SQLite connections after each test.

    ``partner.index.sqlite_base`` caches one connection per (thread, db path)
    for the lifetime of the thread.  The suite opens hundreds of temporary
    workspaces (subagents + runtime index databases), so without releasing
    them the pytest process eventually exhausts ``ulimit -n`` and later tests
    fail with Errno 24 cascades.
    """
    yield
    from partner.index.sqlite_base import close_thread_connections

    close_thread_connections()
