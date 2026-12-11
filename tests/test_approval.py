"""Risk-tiered approval transitions + hash-chained ledger."""
from __future__ import annotations

import json


def test_approval_happy_path_and_rollback(tmp_path):
    from partner.evolution.approval import (approve, latest_state, mark_applied,
                                            rollback)

    assert approve(tmp_path, "feat_1", actor="operator")["ok"] is True
    assert latest_state(tmp_path, "feat_1")["state"] == "approved"
    assert mark_applied(tmp_path, "feat_1")["ok"] is True
    assert rollback(tmp_path, "feat_1", reason="drill")["ok"] is True
    assert latest_state(tmp_path, "feat_1")["state"] == "rolled_back"
    rows = [json.loads(line) for line in
            (tmp_path / "state/evolution/approvals.jsonl").read_text().splitlines()]
    assert rows[1]["prev_hash"] == rows[0]["hash"]
    assert rows[-1]["reason"] == "drill"


def test_invalid_transitions_are_rejected(tmp_path):
    from partner.evolution.approval import approve, mark_applied, reject, rollback

    # cannot apply without approval
    assert mark_applied(tmp_path, "a")["ok"] is False
    assert approve(tmp_path, "a")["ok"] is True
    # cannot reject after approval
    assert reject(tmp_path, "a")["ok"] is False
    # cannot rollback before applied
    assert rollback(tmp_path, "a")["ok"] is False
    assert mark_applied(tmp_path, "a")["ok"] is True
    assert rollback(tmp_path, "a")["ok"] is True
