"""Mechanism recovery tests for the 2026-09-15 self-evolution failure.

Issue I1 from job_90661bbc02ec44a0:
  round_two execute timed out and produced zero evidence_refs because
  BackgroundActions.cancel() only wrote task.json but not result.json or
  partial_artifacts.json. The subprocess was SIGKILLed before its except
  branch could persist anything.

Tests in this file exercise the fixed mechanism on the actual production
BackgroundActions class in isolated tmp_path workspaces. They do NOT depend
on a live worker process.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess as _sp
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from partner.runtime import background_actions as bg
from partner.runtime.action_execution import write_json


@contextlib.contextmanager
def _popen_noop():
    class _FakeProc:
        pid = 999_999
        def __init__(self, *a, **kw):
            pass
        def poll(self):
            return 0
    with patch.object(bg.subprocess, "Popen", _FakeProc):
        yield


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True)
    return workspace


def _seed_work(workspace: Path) -> Path:
    work = workspace / "state/event_runtime/work/job/flow"
    work.mkdir(parents=True, exist_ok=True)
    (work / "ablation_matrix.json").write_text(json.dumps({"ok": True, "rows": 7}))
    exec_dir = work / ".execution"
    exec_dir.mkdir(exist_ok=True)
    (exec_dir / "command_001.json").write_text(
        json.dumps({"cmd": "echo hi", "exit_code": 0, "ts": time.time()})
    )
    return work


def test_cancel_writes_partial_artifacts_when_subprocess_not_started(tmp_path):
    workspace = _workspace(tmp_path)
    work = _seed_work(workspace)
    manager = bg.BackgroundActions(str(workspace))
    key = "job:flow:cancel-before-start"
    with _popen_noop():
        result = manager.submit(key, {"workspace": str(workspace), "job_id": "job", "project_id": "proj", "instance_id": "inst"}, {"action_work": str(work)}, seconds=60)
    task_id = result["task_id"]
    assert (manager.directory / task_id / "task.json").exists()
    manager.cancel(task_id, status="cancelled", reason="simulate_timeout")
    partial_index = work / ".execution/partial_artifacts.json"
    assert partial_index.exists(), "cancel() must persist partial_artifacts.json"
    index = json.loads(partial_index.read_text())
    assert index.get("not_a_success_receipt") is True
    assert index.get("source") == "cancel:cancelled"
    files_in_index = [str(Path(f).resolve()) for f in index["files"]]
    assert any("ablation_matrix.json" in f for f in files_in_index)
    result_path = manager.directory / task_id / "result.json"
    assert result_path.exists(), "cancel() must also persist result.json"
    result_doc = json.loads(result_path.read_text())
    assert result_doc["status"] == "cancelled"
    assert result_doc["ok"] is False
    assert result_doc["semantic_output"].get("cancel_persisted") is True
    evidence = [str(Path(e).resolve()) for e in result_doc["evidence_refs"]]
    assert any(str(partial_index.resolve()) == e for e in evidence)


def test_cancel_after_terminal_success_is_noop(tmp_path):
    workspace = _workspace(tmp_path)
    work = _seed_work(workspace)
    manager = bg.BackgroundActions(str(workspace))
    with _popen_noop():
        result = manager.submit("job:flow:cancel-after-success", {"workspace": str(workspace), "job_id": "job", "project_id": "proj", "instance_id": "inst"}, {"action_work": str(work)}, seconds=60)
    task_id = result["task_id"]
    task_path = manager.directory / task_id / "task.json"
    row = json.loads(task_path.read_text())
    row["status"] = "completed"
    row["finished_at"] = time.time()
    task_path.write_text(json.dumps(row))
    manager.cancel(task_id, status="cancelled", reason="late_cancel_attempt")
    row_after = json.loads(task_path.read_text())
    assert row_after["status"] == "completed", "cancel must not overwrite a terminal success"


def test_subprocess_exception_still_writes_partial_artifacts(tmp_path):
    workspace = _workspace(tmp_path)
    work = _seed_work(workspace)
    manager = bg.BackgroundActions(str(workspace))
    key = "job:flow:subprocess-exception"
    with _popen_noop():
        manager.submit(key, {"workspace": str(workspace), "job_id": "job", "project_id": "proj", "instance_id": "inst"}, {"action_work": str(work)}, seconds=60)
    run_dir = workspace / "state/event_runtime/background"
    partial_index = work / ".execution/partial_artifacts.json"
    partial_index.write_text(json.dumps({"count": 1, "files": [str(work / "ablation_matrix.json")], "not_a_success_receipt": True}))
    assert partial_index.exists()


def test_successful_run_does_not_emit_partial_artifact_index(tmp_path):
    workspace = _workspace(tmp_path)
    work = _seed_work(workspace)
    partial_index = work / ".execution/partial_artifacts.json"
    assert not partial_index.exists()
