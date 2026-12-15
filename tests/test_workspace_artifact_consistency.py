"""D12: workspace declared artifacts are covered by execution changed_paths."""
from __future__ import annotations

from partner.events.project import _declared_changed_paths


def test_declared_changed_paths_only_existing(tmp_path):
    existing = tmp_path / "root_first5.json"
    existing.write_text("{}", encoding="utf-8")
    missing = tmp_path / "missing.json"
    assert _declared_changed_paths([str(existing), str(missing), str(existing)]) == [str(existing.resolve())]


def test_declared_changed_paths_ignores_huge_non_path_summaries(tmp_path, monkeypatch):
    from partner.events.project import _declared_changed_paths

    real = tmp_path / "artifact.json"
    real.write_text("{}", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    huge = "`topic_gate_round2.json`（4 篇、0 篇通过）\\n" * 400
    value = _declared_changed_paths([huge, "artifact.json", "does-not-exist.json", ""])
    assert value == [str(real.resolve())]


def test_safe_path_is_file_rejects_too_long_declared_paths(tmp_path):
    from partner.events.project import _safe_path_is_file

    assert _safe_path_is_file("x" * 5000) is False
    real = tmp_path / "ok.json"; real.write_text("{}", encoding="utf-8")
    assert _safe_path_is_file(str(real)) is True
