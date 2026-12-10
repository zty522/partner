"""Context selector resolves the private knowledge catalog first (docs-local)."""
from __future__ import annotations

from pathlib import Path

from partner.governance import context_selector


def test_default_catalog_prefers_docs_local():
    path = context_selector.default_catalog_path()
    assert path.name == "catalog.yaml"
    assert path.parent.name in {"docs-local", "docs"}
    if (context_selector.REPO_ROOT / "docs-local" / "catalog.yaml").is_file():
        assert path == context_selector.LOCAL_CATALOG


def test_public_catalog_loads_without_runtime_mandatory_docs():
    public = (context_selector.REPO_ROOT / "docs" / "catalog.yaml")
    data = context_selector.load_catalog(public, required_ids=None)
    assert data["documents"]
    ids = {row["id"] for row in data["documents"]}
    assert "rsi_charter" in ids
