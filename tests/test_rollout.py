"""Feature flags/cohort rollout + rollback drill."""
from __future__ import annotations

import json


def test_flag_cohort_rollout():
    from partner.evolution.rollout import is_enabled, set_flag

    import tempfile
    workspace = tempfile.mkdtemp()
    set_flag(workspace, "new_docx", enabled=True, cohort="beta", rollout_percent=100)
    assert is_enabled(workspace, "new_docx", "beta") is True
    assert is_enabled(workspace, "new_docx", "stable") is False
    set_flag(workspace, "partial", enabled=True, rollout_percent=0)
    assert is_enabled(workspace, "partial") is False


def test_rollback_drill_disables_flag_and_marks_rolled_back(tmp_path):
    from partner.evolution.approval import approve, latest_state, mark_applied
    from partner.evolution.rollout import is_enabled, rollback_feature, set_flag

    approve(tmp_path, "feat_rollback", actor="operator")
    mark_applied(tmp_path, "feat_rollback")
    set_flag(tmp_path, "feat_flag", enabled=True, artifact_id="feat_rollback")
    result = rollback_feature(tmp_path, "feat_rollback", flag="feat_flag",
                              reason="drill", actor="operator")
    assert result["ok"] is True
    assert latest_state(tmp_path, "feat_rollback")["state"] == "rolled_back"
    assert is_enabled(tmp_path, "feat_flag") is False
    rows = [json.loads(line) for line in
            (tmp_path / "state/evolution/rollbacks.jsonl").read_text().splitlines()]
    assert rows[-1]["reason"] == "drill"


def test_rollback_requires_applied_state(tmp_path):
    from partner.evolution.rollout import rollback_feature

    assert rollback_feature(tmp_path, "never_applied")["ok"] is False
