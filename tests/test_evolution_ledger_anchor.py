"""External anchors detect history edits and whole-chain recomputation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from partner.evolution import ledger


def _append(ws):
    return ledger.append_event(ws, event_type="test.event", subject_id="s1",
                               project_id="p", actor="tester", payload={"n": 1})


def test_anchor_verify_accepts_intact_chain(tmp_path, monkeypatch):
    monkeypatch.setenv(ledger.ANCHOR_DIR_ENV, str(tmp_path / "anchors"))
    ws = tmp_path / "ws"
    _append(ws)
    _append(ws)
    result = ledger.verify_chain(ws)
    assert result["ok"] is True and result["anchor_ok"] is True
    assert result["events"] == 2 and result["last_hash"]


def test_anchor_detects_modified_history(tmp_path, monkeypatch):
    monkeypatch.setenv(ledger.ANCHOR_DIR_ENV, str(tmp_path / "anchors"))
    ws = tmp_path / "ws"
    _append(ws)
    _append(ws)
    path = ledger.ledger_path(ws)
    lines = path.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["payload"] = {"n": 999}
    lines[0] = json.dumps(first, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    result = ledger.verify_chain(ws)
    assert result["ok"] is False and any("event_hash" in e for e in result["errors"])


def test_anchor_detects_recomputed_chain(tmp_path, monkeypatch):
    monkeypatch.setenv(ledger.ANCHOR_DIR_ENV, str(tmp_path / "anchors"))
    ws = tmp_path / "ws"
    _append(ws)
    _append(ws)
    path = ledger.ledger_path(ws)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    lines[0]["payload"] = {"n": 999}
    prev = ""
    for record in lines:
        body = {key: value for key, value in record.items() if key != "event_hash"}
        record["prev_hash"] = prev
        body["prev_hash"] = prev
        record["event_hash"] = hashlib.sha256(
            (prev + json.dumps(body, ensure_ascii=False, sort_keys=True)).encode()
        ).hexdigest()
        prev = record["event_hash"]
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in lines) + "\n",
                    encoding="utf-8")
    result = ledger.verify_chain(ws)
    assert result["ok"] is False and any("anchor" in e for e in result["errors"])


def test_anchor_write_failure_is_surfaced(tmp_path, monkeypatch):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv(ledger.ANCHOR_DIR_ENV, str(blocker))
    ws = tmp_path / "ws"
    record = _append(ws)
    assert record.get("anchor_error")
    failures = ws / "state/evolution/ledger_anchor_failures.jsonl"
    assert failures.is_file() and "anchor" in failures.read_text(encoding="utf-8")
    result = ledger.verify_chain(ws)
    assert result["ok"] is False and result["anchored"] is False


def test_verify_chain_handles_governance_schema_v1_then_v2(tmp_path, monkeypatch):
    monkeypatch.setenv(ledger.ANCHOR_DIR_ENV, str(tmp_path / "anchors"))
    ws = tmp_path / "ws"
    p = ledger.ledger_path(ws)
    p.parent.mkdir(parents=True)
    first = {"schema_version": 1, "seq": 1, "event_id": "evoevt_x", "event_type": "issue/recorded",
             "occurred_at": "2026-12-14T00:00:00+00:00", "actor": "governance",
             "subject_id": "s", "project_id": "p", "parents": [], "payload": {},
             "evidence_refs": [], "idempotency_key": "k1", "prev_hash": "GENESIS"}
    first["event_hash"] = hashlib.sha256(json.dumps(
        first, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    p.write_text(json.dumps(first, ensure_ascii=False) + "\n", encoding="utf-8")
    ledger.append_event(ws, event_type="cua.audit", subject_id="s", project_id="p",
                        actor="tester", payload={"n": 1})
    result = ledger.verify_chain(ws)
    assert result["ok"] is True and result["events"] == 2
