"""Regression: a failed Event must be carried into the bubble trace as failed."""
import json

from partner.web.turn import _event_rows


def test_event_rows_carry_failed_status(tmp_path):
    log = tmp_path / "state" / "run_logs" / "job_x" / "events.jsonl"
    log.parent.mkdir(parents=True)
    rows = [
        {"kind": "event", "phase": "started", "event_id": "e1",
         "event_type": "presentation.message_critic", "flow_id": "flow_1",
         "status": "running"},
        {"kind": "event", "phase": "finished", "event_id": "e1",
         "event_type": "presentation.message_critic", "flow_id": "flow_1",
         "status": "failed"},
        {"kind": "event", "phase": "finished", "event_id": "e2",
         "event_type": "delivery.send_text", "flow_id": "flow_1",
         "status": "completed"},
    ]
    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    got = {row["event_id"]: row for row in _event_rows(tmp_path, "job_x")}
    assert got["e1"]["status"] == "failed"
    assert got["e2"]["status"] == "completed"
