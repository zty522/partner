"""D12: workspace declared artifacts are covered by execution changed_paths."""
from __future__ import annotations

from partner.events.project import _declared_changed_paths


def test_declared_changed_paths_only_existing(tmp_path):
    existing = tmp_path / "root_first5.json"
    existing.write_text("{}", encoding="utf-8")
    missing = tmp_path / "missing.json"
    assert _declared_changed_paths([str(existing), str(missing), str(existing)]) == [str(existing.resolve())]
