"""Regression: the durable action subprocess must install the composition root.

2026-12-09: production execute kept ending with
``background process exited without terminal receipt`` because
``python -m partner.runtime.background_actions`` resolved kernel ports before
``partner.boot.composer.install()`` had run; ``port 'adapters' is not bound``
killed every durable action at start.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def test_background_action_subprocess_installs_composition_root(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    folder = tmp_path / "action_test"
    folder.mkdir()
    (folder / "input.json").write_text(json.dumps({
        "ctx": {"workspace": str(tmp_path), "job_id": "job_test",
                "project_id": "project_test"},
        "params": {"_background_operation": "unknown_operation",
                   "action_work": str(work)},
        "seconds": 30,
    }), encoding="utf-8")
    (folder / "task.json").write_text(json.dumps({
        "task_id": "action_test", "status": "running", "created_at": 0,
        "deadline": 10 ** 12, "work": str(work),
        "key": "job_test:flow:execute", "job_id": "job_test",
    }), encoding="utf-8")
    repo = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, str(repo / "scripts/runtime/run_background_action.py"), str(folder)],
        cwd=str(repo), capture_output=True, text=True, timeout=180,
    )
    output = proc.stdout + proc.stderr
    assert "PortUnavailable" not in output, output
    result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    assert "unknown background operation" in str(result.get("error")), result
