"""Main evidence_gate ledger: default record_only, config enforce, real events."""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from partner.events.evidence_gate import (
    build_adapter,
    contract_from_experiment,
    load_settings,
    maybe_start_main,
    stop_subscription,
)


def _recent_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _governance_workspace(tmp_path: Path, *, event_name: str = "experiment/completed") -> Path:
    ws = tmp_path / "ws"
    gov = ws / "share" / "mind" / "governance"
    (gov / "experiments").mkdir(parents=True)
    experiment = {
        "experiment_id": "experiment_demo", "issue_id": "issue_demo",
        "hypothesis": "h", "intervention": "i", "baseline": {},
        "success_criteria": ["reproducer passes"], "project_id": "agent_self_evolution",
        "tests": [], "status": "candidate",
    }
    (gov / "experiments" / "experiment_demo.json").write_text(
        json.dumps(experiment, ensure_ascii=False), encoding="utf-8")
    (gov / "promotion_decisions.jsonl").write_text(json.dumps({
        "experiment_id": "experiment_demo", "decision": "inconclusive",
        "candidate_id": "", "metrics_before": {}, "metrics_after": {},
        "evidence": []}, ensure_ascii=False) + "\n", encoding="utf-8")
    event = {
        "schema_version": 1, "seq": 1, "event_id": "evoevt_demo",
        "event_type": event_name, "occurred_at": _recent_iso(),
        "actor": "partner-governance", "subject_id": "experiment_demo",
        "project_id": "agent_self_evolution", "parents": [], "payload": {
            "experiment_id": "experiment_demo", "decision": "inconclusive",
            "candidate_id": "", "metrics_before": {}, "metrics_after": {},
            "evidence": [], "criteria_results": {"expectations_met": False}},
        "evidence_refs": [], "idempotency_key": "k1", "prev_hash": "GENESIS",
    }
    import hashlib
    event["event_hash"] = hashlib.sha256(json.dumps(
        event, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    (gov / "evolution_events.jsonl").write_text(
        json.dumps(event, ensure_ascii=False) + "\n", encoding="utf-8")
    return ws


def test_main_settings_default_record_only_and_config_enforce(tmp_path):
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    assert load_settings(ws)["enabled"] is True
    assert load_settings(ws)["mode"] == "record_only"
    (ws / "config/evidence_gate.json").write_text(json.dumps({
        "enabled": True, "mode": "enforce", "anchor_dir": str(tmp_path / "anchors")}))
    settings = load_settings(ws)
    assert settings["mode"] == "enforce"
    adapter = build_adapter(ws)
    assert adapter.mode == "enforce" and adapter.enabled is True
    (ws / "config/evidence_gate.json").write_text(json.dumps({"enabled": False}))
    assert load_settings(ws)["enabled"] is False
    stop_subscription()


def test_real_governance_experiment_contract_is_honest_and_main_ledger_records(tmp_path):
    ws = _governance_workspace(tmp_path)
    contract = contract_from_experiment(ws, {"experiment_id": "experiment_demo",
                                             "decision": "inconclusive"})
    assert contract["subject"]["subject_id"] == "experiment:experiment_demo"
    assert contract["baseline"]["executed"] is False
    assert contract["candidate"]["executed"] is False
    assert contract["outcome_contract"] == {}
    assert contract["evidence"], "real experiment file must be referenced"
    adapter = build_adapter(ws, mode="record_only", anchor_dir=tmp_path / "anchors")
    verdicts = adapter.poll_once()
    assert len(verdicts) == 1
    verdict = verdicts[0]
    assert verdict["verdict"] == "inconclusive"
    assert verdict["mode"] == "record_only" and verdict["blocked"] is False
    events_path = ws / "state/evidence_gate/events.jsonl"
    ledger_path = ws / "state/evidence_gate/ledger.jsonl"
    assert events_path.is_file() and ledger_path.is_file()
    names = [json.loads(line)["name"] for line in events_path.read_text().splitlines()]
    assert names == ["evidence.recorded", "promotion.verdict"]
    assert json.loads(events_path.read_text().splitlines()[1])["payload"]["verdict"] == "inconclusive"
    gate_ledger = verdict["gate_ledger"]
    assert gate_ledger["chain_ok"] is True and gate_ledger["anchor_ok"] is True
    assert Path(gate_ledger["anchor_path"]).is_file()
    # Cursor prevents a second record.
    assert adapter.poll_once() == []


def test_enforce_config_blocks_incomplete_real_experiment(tmp_path):
    ws = _governance_workspace(tmp_path)
    (ws / "config").mkdir(parents=True)
    (ws / "config/evidence_gate.json").write_text(json.dumps({
        "enabled": True, "mode": "enforce", "anchor_dir": str(tmp_path / "anchors")}))
    adapter = build_adapter(ws)
    assert adapter.mode == "enforce"
    verdicts = adapter.poll_once()
    assert len(verdicts) == 1
    assert verdicts[0]["verdict"] == "inconclusive"
    assert verdicts[0]["blocked"] is True
    assert verdicts[0]["effect"] == "blocked"


def test_main_replay_records_promoted_and_respects_record_only(tmp_path):
    import os
    workspace = Path(os.environ.get("PARTNER_WORKSPACE") or (Path.home() / "partner_workspace"))
    source = workspace / "state/evolution/replays/replay_code_copy"
    if not (source / "replay.json").is_file():
        import pytest
        pytest.skip("real replay evidence not present")
    ws = tmp_path / "ws"
    replay_dir = ws / "state/evolution/replays/replay_code_copy"
    shutil.copytree(source, replay_dir)
    adapter = build_adapter(ws, mode="record_only", anchor_dir=tmp_path / "anchors")
    verdicts = adapter.poll_once()
    replay_verdicts = [v for v in verdicts if v["subject_id"] == "replay:replay_code_copy"]
    assert len(replay_verdicts) == 1
    assert replay_verdicts[0]["verdict"] == "promoted"
    assert replay_verdicts[0]["mode"] == "record_only"
    assert (ws / "state/evidence_gate/ledger.jsonl").is_file()
    assert (ws / "state/evidence_gate/events.jsonl").is_file()


def test_maybe_start_main_respects_disabled_config(tmp_path):
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    (ws / "config/evidence_gate.json").write_text(json.dumps({"enabled": False}))
    assert maybe_start_main(ws) is None
    stop_subscription()


def test_create_app_starts_main_subscription(tmp_path):
    ws = _governance_workspace(tmp_path)
    (ws / "config").mkdir(parents=True)
    (ws / "config/evidence_gate.json").write_text(json.dumps({
        "enabled": True, "mode": "record_only", "interval_seconds": 0.2,
        "anchor_dir": str(tmp_path / "anchors")}))
    stop_subscription()
    from partner.web.app import create_app
    create_app(workspace_root=str(ws))
    deadline = __import__("time").time() + 6
    events = ws / "state/evidence_gate/events.jsonl"
    while __import__("time").time() < deadline and not events.is_file():
        __import__("time").sleep(0.1)
    try:
        assert events.is_file()
        names = [json.loads(line)["name"] for line in events.read_text().splitlines()]
        assert "evidence.recorded" in names and "promotion.verdict" in names
        assert (ws / "state/evidence_gate/ledger.jsonl").is_file()
    finally:
        stop_subscription()
