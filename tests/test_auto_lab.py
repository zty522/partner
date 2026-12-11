"""Auto-lab trigger: evidence/budget/cooldown + starter receipt."""
from __future__ import annotations


def test_auto_lab_requires_evidence_and_budget(tmp_path):
    from partner.evolution.auto_lab import should_trigger, trigger_auto_lab

    assert trigger_auto_lab(tmp_path, evidence=[])["ok"] is False
    calls = []

    def starter(workspace, **kwargs):
        calls.append(kwargs)
        return {"started": True, "job_id": "job_auto"}

    result = trigger_auto_lab(tmp_path, evidence=["job_1: failed"], starter=starter,
                              now=1_000_000)
    assert result["ok"] is True
    assert calls and calls[0]["apply_production"] is False
    # cooldown prevents immediate second run
    second = trigger_auto_lab(tmp_path, evidence=["job_2: failed"], starter=starter,
                              now=1_000_010)
    assert second["ok"] is False and "cooldown" in second["reason"]


def test_auto_lab_daily_budget(tmp_path):
    from partner.evolution.auto_lab import trigger_auto_lab

    def starter(workspace, **kwargs):
        return {"started": True, "job_id": "j"}

    base = 2_000_000
    assert trigger_auto_lab(tmp_path, evidence=["e1"], starter=starter, now=base)["ok"] is True
    assert trigger_auto_lab(tmp_path, evidence=["e2"], starter=starter,
                            now=base + 6 * 3600 + 1)["ok"] is True
    third = trigger_auto_lab(tmp_path, evidence=["e3"], starter=starter,
                             now=base + 12 * 3600 + 2)
    assert third["ok"] is False and "budget" in third["reason"]
