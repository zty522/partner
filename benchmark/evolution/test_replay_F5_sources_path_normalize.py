"""REPLAY_CASE_F5 — sources() 拒绝仓库外路径 + 空 readable 抛 ValueError.

Source contract: partner/events/autonomous_evolution.py sources function.
Pin: resolve to absolute, verify inside repo, normalize to relative,
filter to partner/**/*.py, raise on empty readable.
"""
import json
import pytest
from types import SimpleNamespace
from partner.runtime import evolution_experiment as experiment
from partner.events.autonomous_evolution import sources


def _setup(tmp_path, monkeypatch, *, files_for_read_plan):
    """Patch experiment.REPO to tmp_path, write read_plan.json under
    state/cycles/<job_id>/evolution/, return ctx."""
    monkeypatch.setattr(experiment, "REPO", tmp_path)
    (tmp_path / "partner/observe").mkdir(parents=True, exist_ok=True)
    (tmp_path / "partner/observe/precedents.py").write_text("# test precedent file\n")
    (tmp_path / "partner/observe/notes.txt").write_text("txt content")
    (tmp_path / "benchmark").mkdir(exist_ok=True)
    (tmp_path / "benchmark/test_x.py").write_text("def test_x(): pass\n")
    # sources() reads saved(ctx, 'read_plan') -> state/cycles/<job_id>/evolution/read_plan.json
    cycle_dir = tmp_path / "state/cycles" / "job_replay_F5" / "evolution"
    cycle_dir.mkdir(parents=True, exist_ok=True)
    (cycle_dir / "read_plan.json").write_text(json.dumps({
        "files": files_for_read_plan,
    }))
    return SimpleNamespace(
        workspace=str(tmp_path), project_id="p", instance_id="02",
        job_id="job_replay_F5",
    )


def _params(node_id="sources"):
    return {
        "node_id": node_id,
        "flow_id": "flow_replay_F5",
        "job_id": "job_replay_F5",
        "flow_outputs": {},
    }


def test_F5_repo_relative_path_accepted(tmp_path, monkeypatch):
    ctx = _setup(tmp_path, monkeypatch, files_for_read_plan=[
        {"path": "partner/observe/precedents.py", "reason": "test"}
    ])
    out = sources(ctx, _params())
    assert out["ok"]
    files = out["semantic_output"]["files"]
    assert "partner/observe/precedents.py" in files
    assert files["partner/observe/precedents.py"]["sha256"]  # real sha256


def test_F5_repo_absolute_path_normalized(tmp_path, monkeypatch):
    """Absolute path inside repo -> resolved and normalized to relative."""
    ctx = _setup(tmp_path, monkeypatch, files_for_read_plan=[
        {"path": str(tmp_path / "partner/observe/precedents.py"), "reason": "test abs"},
    ])
    out = sources(ctx, _params())
    assert out["ok"]
    files = out["semantic_output"]["files"]
    assert "partner/observe/precedents.py" in files
    assert str(tmp_path / "partner/observe/precedents.py") not in files


def test_F5_outside_repo_path_silently_skipped(tmp_path, monkeypatch):
    """Path outside REPO is silently skipped when other valid items exist."""
    ctx = _setup(tmp_path, monkeypatch, files_for_read_plan=[
        {"path": "/tmp/outside_repo.py", "reason": "outside"},
        {"path": "partner/observe/precedents.py", "reason": "valid"},
    ])
    out = sources(ctx, _params())
    assert out["ok"]
    files = out["semantic_output"]["files"]
    assert "partner/observe/precedents.py" in files
    assert "/tmp/outside_repo.py" not in files
    assert len(files) == 1


def test_F5_non_py_path_raises_when_no_valid(tmp_path, monkeypatch):
    """Path with non-.py extension + selected non-empty + files empty -> raise ValueError.
    Documented behavior: 'silent skip on per-file basis, loud fail on whole set basis'."""
    ctx = _setup(tmp_path, monkeypatch, files_for_read_plan=[
        {"path": "partner/observe/notes.txt", "reason": "txt"},
    ])
    with pytest.raises(ValueError, match="none of the requested source paths resolved"):
        sources(ctx, _params())


def test_F5_non_partner_path_raises_when_no_valid(tmp_path, monkeypatch):
    """Path outside partner/ + selected non-empty + files empty -> raise ValueError."""
    ctx = _setup(tmp_path, monkeypatch, files_for_read_plan=[
        {"path": "benchmark/test_x.py", "reason": "test"},
    ])
    with pytest.raises(ValueError, match="none of the requested source paths resolved"):
        sources(ctx, _params())


def test_F5_all_paths_skipped_raises_value_error(tmp_path, monkeypatch):
    """selected non-empty but all paths filtered -> raise ValueError."""
    ctx = _setup(tmp_path, monkeypatch, files_for_read_plan=[
        {"path": "/tmp/outside.py", "reason": "outside"},
        {"path": "partner/observe/notes.txt", "reason": "txt"},
    ])
    with pytest.raises(ValueError, match="none of the requested source paths resolved"):
        sources(ctx, _params())


def test_F5_string_path_accepted(tmp_path, monkeypatch):
    """files can be plain strings, not only dicts."""
    ctx = _setup(tmp_path, monkeypatch, files_for_read_plan=[
        "partner/observe/precedents.py"
    ])
    out = sources(ctx, _params())
    assert out["ok"]
    files = out["semantic_output"]["files"]
    assert "partner/observe/precedents.py" in files


def test_F5_existing_tests_collected(tmp_path, monkeypatch):
    """existing_tests field lists all benchmark/test_*.py under repo."""
    ctx = _setup(tmp_path, monkeypatch, files_for_read_plan=[
        {"path": "partner/observe/precedents.py", "reason": "valid"}
    ])
    out = sources(ctx, _params())
    assert out["ok"]
    tests = out["semantic_output"]["existing_tests"]
    assert "benchmark/test_x.py" in tests
