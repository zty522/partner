"""Single-process self-evolution queue."""
from __future__ import annotations

import json


def test_queue_starts_first_and_queues_second(tmp_path, monkeypatch):
    from partner.evolution import queue

    started = []

    def fake_submit(workspace, entry):
        started.append(entry["text"])
        job_id = f"job_{len(started)}"
        jobs = tmp_path / "state/application/jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        (jobs / f"{job_id}.json").write_text(json.dumps({
            "job_id": job_id, "flow_type": "self_improvement_cycle",
            "status": "running", "flow_id": "",
        }), encoding="utf-8")
        return {"submitted": True, "job_id": job_id}

    monkeypatch.setattr(queue, "_submit", fake_submit)
    first = queue.enqueue(tmp_path, "first request", origin="user")
    assert first["ok"] and first["started"] is True
    second = queue.enqueue(tmp_path, "second request", origin="auto")
    assert second["ok"] and second["started"] is False
    assert second["position"] == 1
    snap = queue.snapshot(tmp_path)
    assert snap["running"]["text"] == "first request"
    assert [row["text"] for row in snap["pending"]] == ["second request"]


def test_queue_finishes_running_and_starts_next(tmp_path, monkeypatch):
    from partner.evolution import queue

    started = []

    def fake_submit(workspace, entry):
        started.append(entry["text"])
        return {"submitted": True, "job_id": f"job_{len(started)}"}

    monkeypatch.setattr(queue, "_submit", fake_submit)
    queue.enqueue(tmp_path, "first", origin="user")
    queue.enqueue(tmp_path, "second", origin="user")
    jobs = tmp_path / "state/application/jobs"
    jobs.mkdir(parents=True)
    (jobs / "job_1.json").write_text(json.dumps({
        "job_id": "job_1", "flow_type": "self_improvement_cycle",
        "status": "completed", "flow_id": "",
    }), encoding="utf-8")
    result = queue.tick(tmp_path)
    assert result["running"]["text"] == "second"
    assert started == ["first", "second"]


def test_queue_waits_for_active_evolution_child(tmp_path, monkeypatch):
    from partner.evolution import queue

    started = []

    def fake_submit(workspace, entry):
        started.append(entry["text"])
        job_id = f"job_{len(started)}"
        jobs = tmp_path / "state/application/jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        (jobs / f"{job_id}.json").write_text(json.dumps({
            "job_id": job_id, "flow_type": "self_improvement_cycle",
            "status": "running", "flow_id": "",
        }), encoding="utf-8")
        return {"submitted": True, "job_id": job_id}

    monkeypatch.setattr(queue, "_submit", fake_submit)
    queue.enqueue(tmp_path, "first", origin="user")
    queue.enqueue(tmp_path, "second", origin="user")
    jobs = tmp_path / "state/application/jobs"
    # Root finished, but a self-evolution child is still running.
    (jobs / "job_1.json").write_text(json.dumps({
        "job_id": "job_1", "flow_type": "self_improvement_cycle",
        "status": "completed", "flow_id": "",
    }), encoding="utf-8")
    (jobs / "job_child.json").write_text(json.dumps({
        "job_id": "job_child", "flow_type": "self_evolution",
        "status": "running", "flow_id": "",
    }), encoding="utf-8")
    queue.tick(tmp_path)
    snap = queue.snapshot(tmp_path)
    assert snap["running"]["text"] == "first"
    assert [row["text"] for row in snap["pending"]] == ["second"]


def test_conversation_statuses_reads_only_queue(tmp_path):
    from partner.evolution import queue

    (tmp_path / "state/evolution").mkdir(parents=True)
    (tmp_path / "state/evolution/queue.json").write_text(json.dumps({
        "schema_version": 1, "entries": [
            {"id": "q1", "status": "done", "conversation_id": "conv_aaaaaaaaaaaa",
             "summary": "old"},
            {"id": "q2", "status": "running", "conversation_id": "conv_aaaaaaaaaaaa",
             "summary": "new"},
        ],
    }), encoding="utf-8")
    status = queue.conversation_statuses(tmp_path)["conv_aaaaaaaaaaaa"]
    assert status["status"] == "running"
    assert status["queue_id"] == "q2"
