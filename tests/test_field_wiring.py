"""Acceptance/layered fields must be wired or removed, never doc-only."""
from __future__ import annotations

from pathlib import Path

from scripts.check_field_wiring import scan


def test_current_tree_has_no_doc_only_rsi_fields():
    assert scan(Path(__file__).resolve().parents[1]) == []


def test_docstring_only_field_is_reported(tmp_path):
    partner = tmp_path / "partner"
    partner.mkdir()
    (partner / "x.py").write_text('"""acceptance_criteria layered_rules"""\n', encoding="utf-8")
    problems = scan(tmp_path)
    assert any("acceptance_criteria" in row for row in problems)
    assert any("layered_rules" in row for row in problems)
