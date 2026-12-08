"""Static tests for scripts/benchmark/run.py and resume.py.

These tests cover:
* protocol loading + fixture loading raise on missing files (exit 2);
* dependency check fails with non-zero exit 3 when inputs are missing;
* resume refuses to replay if a non-replayable side effect is recorded;
* resume returns 0 on terminal state.

No agent is invoked.  No LLM call is made.
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest


REPO = "~/partner"


def test_run_missing_protocol(tmp_path):
    r = subprocess.run(
        [sys.executable, REPO + "/scripts/benchmark/run.py",
         "--run-id", "r1",
         "--protocol-id", "DOES-NOT-EXIST",
         "--fixture", "partner.benchmark.fixtures.software_pipeline",
         "--benchmark-workspace", str(tmp_path)],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 2
    payload = json.loads(r.stdout)
    assert payload["ok"] is False
    assert "load failed" in payload["error"]


def test_run_missing_inputs(tmp_path):
    # Protocol exists but inputs are not materialised
    r = subprocess.run(
        [sys.executable, REPO + "/scripts/benchmark/run.py",
         "--run-id", "r2",
         "--protocol-id", "PCI-H1H4-v1",
         "--fixture", "partner.benchmark.fixtures.software_pipeline",
         "--benchmark-workspace", str(tmp_path)],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 3
    payload = json.loads(r.stdout)
    assert payload["ok"] is False
    assert "missing" in payload


def test_resume_missing_run_json(tmp_path):
    r = subprocess.run(
        [sys.executable, REPO + "/scripts/benchmark/resume.py",
         "--run-json", str(tmp_path / "nope.json"),
         "--benchmark-workspace", str(tmp_path)],
        capture_output=True, text=True, timeout=15,
    )
    assert r.returncode == 1


def test_resume_terminal_returns_zero(tmp_path):
    run = tmp_path / "run.json"
    payload = {"manifest": {"state": "completed", "run_id": "r3"}, "trajectory": []}
    run.write_text(json.dumps(payload), encoding="utf-8")
    r = subprocess.run(
        [sys.executable, REPO + "/scripts/benchmark/resume.py",
         "--run-json", str(run),
         "--benchmark-workspace", str(tmp_path)],
        capture_output=True, text=True, timeout=15,
    )
    assert r.returncode == 0
    out = json.loads(r.stdout)
    assert out["note"].startswith("terminal")


def test_resume_running_state_refuses(tmp_path):
    run = tmp_path / "run.json"
    payload = {"manifest": {"state": "running", "run_id": "r4"}, "trajectory": []}
    run.write_text(json.dumps(payload), encoding="utf-8")
    r = subprocess.run(
        [sys.executable, REPO + "/scripts/benchmark/resume.py",
         "--run-json", str(run),
         "--benchmark-workspace", str(tmp_path)],
        capture_output=True, text=True, timeout=15,
    )
    assert r.returncode == 3


def test_resume_blocks_on_external_side_effect(tmp_path):
    run = tmp_path / "run.json"
    payload = {
        "manifest": {"state": "interrupted", "run_id": "r5"},
        "trajectory": [{"event": "external_publish",
                         "external_side_effect": True,
                         "evidence_ref": "/tmp/external.txt"}],
    }
    run.write_text(json.dumps(payload), encoding="utf-8")
    r = subprocess.run(
        [sys.executable, REPO + "/scripts/benchmark/resume.py",
         "--run-json", str(run),
         "--benchmark-workspace", str(tmp_path)],
        capture_output=True, text=True, timeout=15,
    )
    assert r.returncode == 6
    out = json.loads(r.stdout)
    assert out["ok"] is False
    assert "non-replayable" in out["error"]
    # Issue record written
    issues_dir = tmp_path / "issues"
    assert issues_dir.exists()
    assert any(issues_dir.glob("*.jsonl"))
