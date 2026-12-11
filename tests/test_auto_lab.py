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


def test_runtime_auto_lab_is_opt_in_and_excludes_self_evolution(tmp_path, monkeypatch):
    from partner.evolution.auto_lab import maybe_trigger_runtime_auto_lab

    calls = []

    def starter(workspace, **kwargs):
        calls.append(kwargs)
        return {"started": True, "job_id": "job_runtime_lab"}

    monkeypatch.delenv("PARTNER_AUTO_LAB_RUNTIME", raising=False)
    result = maybe_trigger_runtime_auto_lab(tmp_path, job_id="job_1", status="failed",
                                            project_id="p", flow_type="quick_action",
                                            starter=starter)
    assert result["ok"] is False and "disabled" in result["reason"]
    monkeypatch.setenv("PARTNER_AUTO_LAB_RUNTIME", "1")
    excluded = maybe_trigger_runtime_auto_lab(tmp_path, job_id="job_2", status="failed",
                                             project_id="agent_self_evolution",
                                             flow_type="self_evolution", starter=starter)
    assert excluded["ok"] is False and "excluded" in excluded["reason"]
    result = maybe_trigger_runtime_auto_lab(tmp_path, job_id="job_3", status="failed",
                                            project_id="p", flow_type="quick_action",
                                            starter=starter)
    assert result["ok"] is True and calls
