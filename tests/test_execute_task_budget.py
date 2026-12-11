"""Adapter execute_task budget call must tolerate adapters without seconds=."""
from __future__ import annotations


def test_execute_task_with_budget_falls_back_for_legacy_adapter():
    from partner.events.project import execute_task_with_budget

    class Legacy:
        def __init__(self):
            self.calls = []

        def execute_task(self, prompt):
            self.calls.append(prompt)
            return "legacy reply"

    adapter = Legacy()
    assert execute_task_with_budget(adapter, "do work", 900) == "legacy reply"
    assert adapter.calls == ["do work"]


def test_execute_task_with_budget_passes_seconds_when_supported():
    from partner.events.project import execute_task_with_budget

    class Modern:
        def __init__(self):
            self.seconds = None

        def execute_task(self, prompt, *, seconds=240):
            self.seconds = seconds
            return "modern"

    adapter = Modern()
    assert execute_task_with_budget(adapter, "x", 900) == "modern"
    assert adapter.seconds == 900


def test_execute_task_with_budget_does_not_mask_unrelated_type_error():
    from partner.events.project import execute_task_with_budget

    class Broken:
        def execute_task(self, prompt):
            raise TypeError("unrelated bug")

    try:
        execute_task_with_budget(Broken(), "x", 900)
    except TypeError as exc:
        assert "unrelated" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("unrelated TypeError must propagate")
