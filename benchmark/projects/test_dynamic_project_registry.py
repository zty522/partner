"""Tests for partner.projects.dynamic_project_registry.  ADR 0099 §3."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from partner.projects.dynamic_project_registry import (
    DynamicProjectRegistry,
    ProjectRecord,
)


def _write_registry(root: Path, projects: dict) -> None:
    reg_path = root / "share" / "projects" / "registry.json"
    reg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"projects": projects, "updated_at": "2026-09-12T00:00:00Z"}
    reg_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_brief(root: Path, project_id: str, body: str) -> None:
    p = root / "share" / "projects" / project_id / "project_brief.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        f"# {project_id}\n\n## Goal\n{body}\n",
        encoding="utf-8",
    )


def test_list_projects_excludes_archived_by_default(tmp_path):
    _write_registry(tmp_path, {
        "ompA_inhibitor": {"status": "active", "owner_instance": "02",
                           "summary": "针对 OmpA 外膜蛋白的分子生成"},
        "old_seed":       {"status": "archived", "owner_instance": "01",
                           "summary": "x"},
    })
    reg = DynamicProjectRegistry(workspace_root=tmp_path)
    projects = reg.list_projects()
    assert [p.project_id for p in projects] == ["ompA_inhibitor"]


def test_list_projects_includes_archived_when_asked(tmp_path):
    _write_registry(tmp_path, {
        "p_active":   {"status": "active",   "owner_instance": "02", "summary": "x"},
        "p_archived": {"status": "archived", "owner_instance": "01", "summary": "y"},
    })
    reg = DynamicProjectRegistry(workspace_root=tmp_path)
    projects = reg.list_projects(include_archived=True)
    assert {p.project_id for p in projects} == {"p_active", "p_archived"}


def test_get_brief_summary_reads_first_meaningful_line(tmp_path):
    _write_brief(tmp_path, "ompA_inhibitor", "针对外膜蛋白 A 设计分子生成算法")
    reg = DynamicProjectRegistry(workspace_root=tmp_path)
    summary = reg.get_brief_summary("ompA_inhibitor")
    assert "针对外膜蛋白 A 设计分子生成算法" in summary


def test_get_brief_summary_returns_empty_for_missing(tmp_path):
    reg = DynamicProjectRegistry(workspace_root=tmp_path)
    assert reg.get_brief_summary("nonexistent") == ""


def test_semantic_retrieve_none_backend_returns_empty(tmp_path):
    """Per user decision 2026-09-12: Phase 2 stub is 'none'."""
    _write_registry(tmp_path, {
        "ompA_inhibitor": {"status": "active", "owner_instance": "02",
                           "summary": "针对外膜蛋白 A 设计分子生成算法"},
    })
    reg = DynamicProjectRegistry(workspace_root=tmp_path, backend="none")
    assert reg.semantic_retrieve("我想做 OmpA 抑制剂") == []


def test_semantic_retrieve_tfidf_matches_relevant_brief(tmp_path):
    _write_registry(tmp_path, {
        "ompA_inhibitor": {"status": "active", "owner_instance": "02",
                           "summary": "针对外膜蛋白 A 设计分子生成算法"},
        "rna_seq_project": {"status": "active", "owner_instance": "05",
                           "summary": "基于 RNA-seq 数据预测年龄"},
    })
    reg = DynamicProjectRegistry(workspace_root=tmp_path, backend="tfidf")
    hits = reg.semantic_retrieve("针对 OmpA 蛋白质设计靶向小分子")
    assert hits, "tfidf backend should return at least one hit"
    assert hits[0].project_id == "ompA_inhibitor"


def test_semantic_retrieve_tfidf_ignores_archived(tmp_path):
    _write_registry(tmp_path, {
        "seed_ompA": {"status": "archived", "owner_instance": "02",
                      "summary": "针对外膜蛋白 A 设计分子生成算法"},
        "current": {"status": "active", "owner_instance": "02",
                    "summary": "molecular_generation experiment"},
    })
    reg = DynamicProjectRegistry(workspace_root=tmp_path, backend="tfidf")
    hits = reg.semantic_retrieve("针对 OmpA 设计分子生成算法")
    assert all(h.project_id != "seed_ompA" for h in hits)


def test_semantic_retrieve_empty_query_returns_empty(tmp_path):
    _write_registry(tmp_path, {
        "p": {"status": "active", "owner_instance": "01", "summary": "foo bar"},
    })
    reg = DynamicProjectRegistry(workspace_root=tmp_path, backend="tfidf")
    assert reg.semantic_retrieve("") == []


def test_embedding_backend_stub_returns_empty(tmp_path):
    """embedding backend is a placeholder until ADR 0100."""
    _write_registry(tmp_path, {
        "p": {"status": "active", "owner_instance": "01", "summary": "anything"},
    })
    reg = DynamicProjectRegistry(workspace_root=tmp_path, backend="embedding")
    assert reg.semantic_retrieve("anything") == []


def test_workspace_can_be_instance_dir(tmp_path):
    """DynamicProjectRegistry collapses .../instances/<id> to root."""
    _write_registry(tmp_path, {
        "p": {"status": "active", "owner_instance": "02", "summary": "x"},
    })
    inst = tmp_path / "instances" / "02"
    inst.mkdir(parents=True)
    reg = DynamicProjectRegistry(workspace_root=inst)
    assert reg.list_projects()[0].project_id == "p"
