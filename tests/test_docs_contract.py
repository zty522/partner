"""Public RSI docs contract: front matter, generated catalog, sanitized links."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


def test_public_docs_tree_is_committable_and_has_core_contracts():
    for rel in ("docs/README.md", "docs/catalog.yaml",
                "docs/rsi/charter.md", "docs/rsi/autonomy.md", "docs/rsi/usage.md",
                "docs/rsi/interfaces/usage_read_api.md",
                "docs/rsi/evolution/gates.md",
                "docs/rsi/knowledge/index.json"):
        assert (ROOT / rel).is_file(), rel
    # private working docs must not live in the public tree
    assert not (DOCS / "current_status.md").exists()
    # docs-local/ is gitignored: a clean public clone (GitHub CI) has no
    # docs-local tree, so only enforce the private status file when the local
    # private tree exists.
    local_docs = ROOT / "docs-local"
    if local_docs.is_dir():
        assert (local_docs / "current_status.md").is_file()


def test_catalog_is_generated_and_current():
    result = subprocess.run([sys.executable, "tools/build_docs_catalog.py", "--check"],
                            cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    data = __import__("yaml").safe_load((DOCS / "catalog.yaml").read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["documents"]
    ids = [row["id"] for row in data["documents"]]
    assert len(ids) == len(set(ids))
    assert {row["tier"] for row in data["documents"]} <= {"L1", "L2", "L3", "L4"}


def test_docs_check_passes_and_rejects_private_patterns():
    result = subprocess.run([sys.executable, "scripts/check_docs.py"],
                            cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


def test_knowledge_index_is_valid_machine_data():
    index = json.loads((DOCS / "rsi" / "knowledge" / "index.json").read_text(encoding="utf-8"))
    assert index["schema_version"] == 1
    assert isinstance(index["entries"], list)
