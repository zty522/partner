"""D6/D7: notifications and summaries come from receipts; only applied says 已落地."""
from __future__ import annotations

import json
from pathlib import Path

from partner.evolution import queue
from partner.evolution.receipts import load_evolution_receipt, summary_from_receipt


def _cycle(tmp_path: Path, job_id: str, files: dict[str, dict]) -> Path:
    base = tmp_path / "state/cycles" / job_id / "evolution"
    base.mkdir(parents=True)
    for name, value in files.items():
        (base / name).write_text(json.dumps(value), encoding="utf-8")
    return base


def _job(tmp_path: Path, job_id: str, status="completed") -> dict:
    return {"job_id": job_id, "flow_type": "self_improvement_cycle", "status": status,
            "flow_id": "", "created_at": "2026-12-15T00:00:00+00:00",
            "finished_at": "2026-12-15T00:01:00+00:00"}


def test_no_attempt_receipt_is_truthful_and_does_not_say_landed(tmp_path):
    job_id = "job_no_attempt"
    _cycle(tmp_path, job_id, {
        "decision.json": {"decision": "inconclusive", "selected_attempt": None,
                          "production_effective": False, "reason": "attempt 1: no change"},
        "isolate_1.json": {"ready": False, "reason": "missing frozen test file"},
        "baseline_1.json": {"executed": False}, "candidate_run_1.json": {"executed": False},
        "apply_source.json": {"status": "no_attempt", "production_effective": False},
        "release_compare.json": {"decision": "rejected_no_progress", "reason": "one side produced no cases"},
        "record.json": {"production_effective": False, "attempt_count": 4},
    })
    receipt = load_evolution_receipt(tmp_path, job_id)
    assert receipt["state"] == "no_attempt" and receipt["production_effective"] is False
    summary, production, state = queue._summary_and_effective(tmp_path, _job(tmp_path, job_id))
    assert production is False and state == "no_attempt"
    assert "未形成可落地" in summary and "源码未修改" in summary
    assert "已落地" not in summary and "已验证通过" not in summary and "已修改" not in summary
    entry = {"id": "q1", "conversation_id": "conv_aaaaaaaaaaaa", "job_id": job_id}
    queue._notify_conversation(tmp_path, entry, "done", summary, production, state)
    note = json.loads((tmp_path / "state/evolution/notifications/q1.json").read_text())
    assert note["execution_state"] == "no_attempt"
    assert "已落地" not in note["text"] and "落地生产" not in note["text"]
    assert "没有形成可落地" in note["text"]


def test_inconclusive_receipt_never_claims_landed(tmp_path):
    job_id = "job_inconclusive"
    _cycle(tmp_path, job_id, {
        "decision.json": {"decision": "inconclusive", "selected_attempt": 1,
                          "production_effective": False},
        "isolate_1.json": {"ready": True}, "baseline_1.json": {"executed": True},
        "candidate_run_1.json": {"executed": True},
        "apply_source.json": {"status": "not_applied", "production_effective": False,
                              "reason": "runtime verification failed"},
        "runtime_verify.json": {"status": "failed", "production_effective": False},
        "record.json": {"production_effective": False, "attempt_count": 1},
    })
    receipt = load_evolution_receipt(tmp_path, job_id)
    assert receipt["state"] == "inconclusive" and receipt["pair_runs"] == 2
    summary, production, state = queue._summary_and_effective(tmp_path, _job(tmp_path, job_id))
    assert state == "inconclusive" and production is False
    assert "未落地" in summary and "已落地" not in summary
    assert "已修改" not in summary and "已验证通过" not in summary


def test_applied_receipt_is_only_state_allowed_to_say_landed(tmp_path):
    job_id = "job_applied"
    _cycle(tmp_path, job_id, {
        "decision.json": {"decision": "promoted", "selected_attempt": 1,
                          "production_effective": True},
        "isolate_1.json": {"ready": True}, "baseline_1.json": {"executed": True},
        "candidate_run_1.json": {"executed": True},
        "apply_source.json": {"status": "applied", "production_effective": True,
                              "files": ["partner/x.py"]},
        "runtime_verify.json": {"status": "completed", "production_effective": True, "all_ok": True},
        "rollback.json": {"status": "not_required", "production_effective": True},
        "record.json": {"production_effective": True, "attempt_count": 1},
    })
    receipt = load_evolution_receipt(tmp_path, job_id)
    assert receipt["state"] == "applied" and receipt["production_effective"] is True
    summary, production, state = queue._summary_and_effective(tmp_path, _job(tmp_path, job_id))
    assert state == "applied" and production is True
    assert "已落地" in summary and "生效" in summary
    entry = {"id": "q2", "conversation_id": "conv_aaaaaaaaaaaa", "job_id": job_id}
    queue._notify_conversation(tmp_path, entry, "done", summary, production, state)
    note = json.loads((tmp_path / "state/evolution/notifications/q2.json").read_text())
    assert note["execution_state"] == "applied"
    assert "落地生产" in note["text"]
    assert "没有形成可落地" not in note["text"]


def test_summary_helper_has_no_false_positive_on_missing_receipts(tmp_path):
    receipt = load_evolution_receipt(tmp_path, "job_missing")
    assert receipt["state"] == "no_attempt" and receipt["production_effective"] is False
    summary = summary_from_receipt(receipt)
    assert "未形成" in summary and "已落地" not in summary


def test_narrative_uses_receipt_not_model_claims(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from partner.events.improvement import improvement

    job_id = "job_narr"
    _cycle(tmp_path, job_id, {
        "decision.json": {"decision": "inconclusive", "selected_attempt": None,
                          "production_effective": False},
        "isolate_1.json": {"ready": False, "reason": "missing frozen test file"},
        "baseline_1.json": {"executed": False}, "candidate_run_1.json": {"executed": False},
        "apply_source.json": {"status": "no_attempt", "production_effective": False},
        "record.json": {"production_effective": False, "attempt_count": 1},
    })
    flow_id = "flow_narr"
    flows = tmp_path / "state/event_flows"
    flows.mkdir(parents=True)
    (flows / f"{flow_id}.json").write_text(json.dumps({"flow_type": "self_improvement_cycle"}), encoding="utf-8")
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id=job_id, flow_id=flow_id,
                          working_dir=str(tmp_path / "work"))

    def no_llm(*args, **kwargs):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr("partner.events._llm.call_model", no_llm)
    params = {
        "flow_id": flow_id,
        "request": "请对 Partner 自身做一次自进化",
        "flow_outputs": {
            "opportunity_select": {"semantic_output": {"selected": [{"symptom": "气泡夸大"}]}},
            "outcome_settle": {"semantic_output": {"production_effective": False,
                                                   "result": {"decision": {"decision": "inconclusive"}}}},
        },
    }
    result = improvement.improvement_narrative(ctx, params)
    value = result["semantic_output"]
    milestone = value["milestone_message"]
    assert value["self_evolution"]["execution_state"] == "no_attempt"
    assert value["self_evolution"]["production_effective"] is False
    assert "已修改" not in milestone and "已落地" not in milestone
    assert "没有候选通过隔离验证" in milestone
    assert "各检查项均符合预期" not in milestone
