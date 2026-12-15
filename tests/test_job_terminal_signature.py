"""D10: job_terminal signature is over the stored (sanitized) payload."""
from __future__ import annotations

import json

from partner.runtime.event_run_log import EventRunLog, _digest, sanitize

_TERMINAL_KEYS = (
    "kind", "status", "flow_id", "flow_type", "error",
    "completed_node_ids", "failed_node_ids", "skipped_node_ids", "final_outputs",
)


def test_terminal_signature_recomputes_from_sanitized_storage(tmp_path):
    log = EventRunLog(tmp_path, "job_signature_test")
    raw_outputs = {"api_key": "sk-live-secret", "note": "public", "nested": {"token": "abc"}}
    log.terminal(
        status="completed", flow_id="flow_1", flow_type="quick_action",
        error="", completed_nodes=["done"], failed_nodes=[], skipped_nodes=[],
        final_outputs=raw_outputs,
    )
    state = json.loads((log.directory / ".job_terminal_state.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in log.events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    terminal = [row for row in rows if row.get("kind") == "job_terminal"][-1]
    stored = {key: terminal[key] for key in _TERMINAL_KEYS}
    assert stored["final_outputs"]["api_key"] == "[REDACTED]"
    assert stored["final_outputs"]["nested"]["token"] == "[REDACTED]"
    assert "sk-live-secret" not in log.events_path.read_text(encoding="utf-8")
    assert state["signature"] == _digest(stored)
    # The old pre-redaction signature would not match the stored row.
    assert state["signature"] != _digest({
        "kind": "job_terminal", "status": "completed", "flow_id": "flow_1",
        "flow_type": "quick_action", "error": "", "completed_node_ids": ["done"],
        "failed_node_ids": [], "skipped_node_ids": [], "final_outputs": raw_outputs,
    })
