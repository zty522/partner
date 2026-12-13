"""Workspace tasks must run in the project tree, not the Job sandbox."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace


def test_current_workspace_task_detection():
    from partner.events.project import _is_current_workspace_task

    assert _is_current_workspace_task("请读取当前工作区根目录，列出前5个条目并新建文件")
    assert _is_current_workspace_task("read current workspace root README.md and create probe")
    assert not _is_current_workspace_task("调研心肌数字孪生相关论文")


def test_resolve_current_workspace_stays_in_shared_tree(tmp_path, monkeypatch):
    import partner.events.project as project

    ctx = SimpleNamespace(workspace=str(tmp_path / "ws"))
    monkeypatch.setattr(project.Path, "cwd", classmethod(lambda cls: tmp_path))
    resolved = project._resolve_current_workspace(
        ctx, "请读取当前工作区根目录，列出文件并新建 probe.md")
    assert resolved == tmp_path
