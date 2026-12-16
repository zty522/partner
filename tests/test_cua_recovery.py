"""CUA recovery (2026-12-16): durable turn receipt + non-idempotent no-replay.

Incident: heartbeat cancelled the in-flight computer_use turn; the handler
thread nevertheless finished the desktop work, but its result was discarded.
Recovery then marked the event cancelled and replayed the whole turn, risking
duplicate local_write/local_run side effects.  Fix:
- cua_run persists its output to state/cua/turn_results/<job>.json;
- recovery settles from that receipt (or an already-written node_output);
- computer_use.run is non-idempotent, so a genuine interruption is blocked for
  human verification instead of being replayed automatically.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from partner.event_fabric.flows import EventFlowController, EventFlowState, EventFlowStore, definition_from_dict
from partner.event_fabric.ledger import EventLedger
from partner.events import entry as entry_events
from partner.runtime.worker_checkpoint import (
    _settle_recovered_output,
    read_cua_turn_receipt,
)

ROOT = Path(__file__).resolve().parents[1]


def test_computer_use_run_is_non_idempotent():
    defs = {d.name: d for d in entry_events.DEFINITIONS}
    assert defs["computer_use.run"].idempotent is False
    assert defs["computer_use.verify"].idempotent is True


def test_cua_run_persists_receipt_for_recovery(monkeypatch, tmp_path):
    marker = {"answer": "已在桌面创建 新建表格.xlsx（2086 字节，6 个成员）。", "status": "done"}

    def fake_run_cua_turn(**kwargs):
        return {"text": marker["answer"], "status": marker["status"], "session_id": kwargs["session_id"]}

    class FakeService:
        def list_actions(self, session_id=None, limit=50):
            return []

    monkeypatch.setattr("partner.cua.chat_runner.run_cua_turn", fake_run_cua_turn)
    monkeypatch.setattr("partner.cua.service.get_cua_service", lambda ws: FakeService())
    ctx = SimpleNamespace(job_id="job_receipt", event_id="evt_receipt", workspace=str(tmp_path))
    params = {
        "intent_contract": {
            "web_session_id": "conv_receipt", "entry_provider": "fake",
            "original_request": "帮我在桌面上创建一个excel表格",
        },
        "flow_outputs": {"understand": {"enabled": True, "session_id": "cua:conv_receipt"}},
    }
    out = entry_events.cua_run(ctx, params)
    assert out["ok"] is True and out["status"] == "completed"
    assert "新建表格.xlsx" in out["answer"]

    receipt_path = tmp_path / "state/cua/turn_results/job_receipt.json"
    assert receipt_path.is_file()
    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert payload["job_id"] == "job_receipt" and payload["event_id"] == "evt_receipt"
    assert payload["node_id"] == "computer_use"
    recovered = read_cua_turn_receipt(tmp_path, "job_receipt", "evt_receipt")
    assert recovered is not None and recovered["answer"] == out["answer"]
    # A receipt from a different (older) event must not be applied to a replay.
    assert read_cua_turn_receipt(tmp_path, "job_receipt", "evt_other") is None
    assert read_cua_turn_receipt(tmp_path, "job_missing", "evt_receipt") is None


def test_recovery_settles_from_cua_receipt_without_replay(tmp_path):
    definition = definition_from_dict(json.loads(
        (ROOT / "partner/event_flows/definitions/computer_use__1.0.0.json").read_text(encoding="utf-8")))
    store = EventFlowStore(tmp_path)
    ledger = EventLedger(tmp_path)
    controller = EventFlowController(store)
    event = ledger.create("computer_use.run", "computer_use", job_id="job_rec", node_id="computer_use",
                          status="running")
    state = EventFlowState(
        flow_id="flow_rec", flow_type="computer_use", definition_version="1.0.0",
        catalog_version="test", task_id="job_rec", project_id="p", instance_id="i",
        ready_node_ids=["computer_use"], current_event_id=event.event_id, status="running",
    )
    store.save(state)
    output = {
        "ok": True, "status": "completed", "answer": "已创建 新建表格.xlsx（2086B）",
        "summary": "已创建 新建表格.xlsx（2086B）", "actions": [], "session_id": "cua:x",
        "evidence_refs": [], "files": [],
    }
    receipt = tmp_path / "state/cua/turn_results/job_rec.json"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(json.dumps({"job_id": "job_rec", "event_id": event.event_id,
                                   "node_id": "computer_use", "output": output}, ensure_ascii=False),
                       encoding="utf-8")

    from partner.runtime.worker_checkpoint import read_cua_turn_receipt as read_receipt

    recovered = read_receipt(tmp_path, "job_rec", event.event_id)
    assert recovered is not None
    worker = SimpleNamespace(ledger=ledger, controller=controller, store=store)
    _settle_recovered_output(worker, SimpleNamespace(job_id="job_rec"), state, definition,
                             "computer_use", event.event_id, recovered, source="CUA turn receipt")
    saved = store.load("flow_rec")
    assert saved.current_event_id == ""
    assert "computer_use" in saved.completed_node_ids and "computer_use" not in saved.failed_node_ids
    assert saved.node_outputs["computer_use"]["answer"] == output["answer"]
    summaries = ledger.recent_summaries(limit=50, include_audit=True)
    row = next(r for r in summaries if r.get("event_id") == event.event_id)
    assert row["status"] == "completed"
    assert "新建表格.xlsx" in (row.get("headline") or "")


def test_recovery_settles_from_existing_node_output(tmp_path):
    definition = definition_from_dict(json.loads(
        (ROOT / "partner/event_flows/definitions/computer_use__1.0.0.json").read_text(encoding="utf-8")))
    store = EventFlowStore(tmp_path)
    ledger = EventLedger(tmp_path)
    controller = EventFlowController(store)
    event = ledger.create("computer_use.run", "computer_use", job_id="job_out", node_id="computer_use",
                          status="running")
    existing = {"ok": True, "status": "completed", "answer": "已有输出", "summary": "已有输出"}
    state = EventFlowState(
        flow_id="flow_out", flow_type="computer_use", definition_version="1.0.0",
        catalog_version="test", task_id="job_out", project_id="p", instance_id="i",
        ready_node_ids=["computer_use"], current_event_id=event.event_id, status="running",
        node_outputs={"computer_use": existing},
    )
    store.save(state)
    worker = SimpleNamespace(ledger=ledger, controller=controller, store=store)
    _settle_recovered_output(worker, SimpleNamespace(job_id="job_out"), state, definition,
                             "computer_use", event.event_id, existing, source="flow node_outputs")
    saved = store.load("flow_out")
    assert saved.current_event_id == "" and "computer_use" in saved.completed_node_ids
    assert saved.node_outputs["computer_use"] == existing
