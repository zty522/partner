"""Cycle-exit contract tests for the single-entry design (2026-12-08).

The product decision: ``route`` is a single gateway that only answers
"is this round over?" with ``continue`` / ``complete``.  Learning belongs to
plan/flow, and a PDF report is only produced when the request explicitly asks
for one -- never as an automatic wrap-up step.

These tests stay fast: no model calls, no worker loop, no network.  The cycle
exit is exercised on a stub worker through the real
``EventWorker._maybe_continue_iteration`` implementation, so the assertions
pin the production branch instead of a copied re-implementation.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import MethodType, SimpleNamespace

import pytest


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
class _StubFlow:
    def __init__(self, selected_route: str = "complete", node_outputs: dict | None = None):
        self.selected_route = selected_route
        self.node_outputs = node_outputs or {}


class _StubStore:
    def __init__(self, flow: _StubFlow):
        self._flow = flow

    def load(self, flow_id: str) -> _StubFlow:
        return self._flow


def _make_job(**overrides):
    record = {
        "job_id": "job_cycle_test",
        "project_id": "proj_test",
        "title": "cycle route test",
        "request": "检查 web 服务是否健康并给出建议",
        "flow_id": "flow_test",
        "flow_type": "project_iteration",
        "root_event_id": "root_test",
        "status": "completed",
        "channel": "web",
        "sender_id": "sender_test",
        "persona_hint": "",
        "origin_instance": "instance_test",
        "assigned_instance": "instance_test",
        "intake_instance_id": "instance_test",
        "report_policy": "none",
        "attachments": [],
        "intent_contract": {"original_request": "检查 web 服务是否健康并给出建议"},
    }
    record.update(overrides)
    return SimpleNamespace(**record)


def _stub_worker(flow: _StubFlow, root: Path, calls: dict):
    """Stub the worker side effects while keeping the real decision predicate."""
    from partner.runtime.event_worker import EventWorker

    worker = SimpleNamespace()
    worker.root = root
    worker.shared_mode = True
    worker.store = _StubStore(flow)
    worker._explicit_pdf_requested = MethodType(EventWorker._explicit_pdf_requested, worker)
    worker._maybe_start_report = lambda job: calls.__setitem__("report", calls["report"] + 1)
    worker._enqueue_followup = lambda job: calls.__setitem__("followup", calls["followup"] + 1)
    return worker, EventWorker


# ---------------------------------------------------------------------------
# (a) route is a two-value gateway
# ---------------------------------------------------------------------------
def test_decision_only_allows_continue_and_complete():
    from partner.events import decision

    assert decision.ALLOWED_ROUTES == {"continue", "complete"}
    # The old six-way vocabulary (waiting/report/active_learning/...) is gone.
    for legacy in ("continue_project", "active_learning", "self_evolution", "waiting", "report"):
        assert legacy not in decision.ALLOWED_ROUTES


# ---------------------------------------------------------------------------
# (b) complete wraps up without auto-creating report work
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("selected_route", ["complete", "waiting", "report", "active_learning", "self_evolution"])
def test_complete_path_creates_no_report_or_followup_job(tmp_path, selected_route):
    flow = _StubFlow(selected_route=selected_route)
    calls = {"report": 0, "followup": 0}
    worker, EventWorker = _stub_worker(flow, tmp_path, calls)

    EventWorker._maybe_continue_iteration(worker, _make_job())

    # No pdf_report job, no enqueue_work report job, no next round job.
    assert calls == {"report": 0, "followup": 0}


def test_complete_path_starts_report_only_when_pdf_was_explicitly_requested(tmp_path):
    flow = _StubFlow(selected_route="complete")
    for contract, expected in (
        ({"execution_constraints": {"report_pdf": True}}, 1),
        ({"mode": "report"}, 1),
        ({"mode": "project_iteration"}, 0),
        ({"execution_constraints": {"report_pdf": False}}, 0),
    ):
        calls = {"report": 0, "followup": 0}
        worker, EventWorker = _stub_worker(flow, tmp_path, calls)
        EventWorker._maybe_continue_iteration(worker, _make_job(intent_contract=dict(contract)))
        assert calls["report"] == expected, contract
        assert calls["followup"] == 0


def test_continue_without_concrete_next_step_wraps_up(tmp_path):
    # route says continue but the flow offers no executable next step: converge.
    flow = _StubFlow(selected_route="continue", node_outputs={})
    calls = {"report": 0, "followup": 0}
    worker, EventWorker = _stub_worker(flow, tmp_path, calls)

    EventWorker._maybe_continue_iteration(worker, _make_job())

    assert calls == {"report": 0, "followup": 0}


# ---------------------------------------------------------------------------
# (c) continue is bounded by max rounds
# ---------------------------------------------------------------------------
def test_continue_is_bounded_by_project_iteration_max_rounds(tmp_path, monkeypatch, caplog):
    from partner.index import resource_catalog

    config = tmp_path / "config"
    config.mkdir()
    (config / "partner_config.json").write_text(
        json.dumps({"runtime": {"project_iteration_max_rounds": 2}}), encoding="utf-8")

    flow = _StubFlow(
        selected_route="continue",
        node_outputs={"route": {"semantic_output": {"next_event_candidates": ["核验 /healthz 返回码"]}}},
    )
    calls = {"report": 0, "followup": 0}
    worker, EventWorker = _stub_worker(flow, tmp_path, calls)

    # Two rounds already ran under this root -> the limit is reached.
    monkeypatch.setattr(
        resource_catalog, "related_jobs",
        lambda workspace, root_event_id, flow_type="project_iteration": ["job_1", "job_2"],
    )
    with caplog.at_level(logging.INFO, logger="partner.runtime.event_worker"):
        EventWorker._maybe_continue_iteration(worker, _make_job())

    assert calls["followup"] == 0, "max_rounds must stop the next cycle job"
    assert calls["report"] == 0, "complete at the round limit must not auto-report"
    assert any("rounds=2/2" in record.getMessage() for record in caplog.records)


def test_continue_defaults_to_three_rounds(tmp_path, monkeypatch, caplog):
    from partner.index import resource_catalog

    flow = _StubFlow(
        selected_route="continue",
        node_outputs={"route": {"semantic_output": {"next_event_candidates": ["核验 /healthz 返回码"]}}},
    )
    calls = {"report": 0, "followup": 0}
    worker, EventWorker = _stub_worker(flow, tmp_path, calls)

    monkeypatch.setattr(
        resource_catalog, "related_jobs",
        lambda workspace, root_event_id, flow_type="project_iteration": ["job_1", "job_2", "job_3"],
    )
    with caplog.at_level(logging.INFO, logger="partner.runtime.event_worker"):
        EventWorker._maybe_continue_iteration(worker, _make_job())

    assert calls["followup"] == 0
    assert any("rounds=3/3" in record.getMessage() for record in caplog.records)


# ---------------------------------------------------------------------------
# (d) dead flows are gone from the registry
# ---------------------------------------------------------------------------
def test_removed_dead_flows_are_not_registered(tmp_path):
    from partner.event_flows import build_flow_registry

    registry = build_flow_registry(str(tmp_path))
    assert "partner_loop_bench_subject" not in registry.names()
    with pytest.raises(KeyError):
        registry.get("partner_loop_bench_subject")


# ---------------------------------------------------------------------------
# (e) no flow (current or pinned version) declares a continuation node
# ---------------------------------------------------------------------------
def test_no_flow_declares_a_continuation_node(tmp_path):
    from partner.event_flows import build_flow_registry

    registry = build_flow_registry(str(tmp_path))
    flows = list(registry._flows.values()) + list(registry._versions.values())
    offenders = sorted({
        f"{flow.name}@{flow.version}"
        for flow in flows
        if any(node.node_id == "continuation" for node in flow.nodes)
    })
    assert offenders == [], f"continuation nodes must be removed: {offenders}"


# ---------------------------------------------------------------------------
# (f) outbound message tail dedupe (single closing summary)
# ---------------------------------------------------------------------------
def test_message_tail_dedupe_keeps_single_summary_line():
    from partner.events.report.presentation import _dedupe_message_tail

    text = "结论一。\n一句话总结：整体进展顺利。\n一句话总结：整体进展顺利。"
    out = _dedupe_message_tail(text)
    assert out.count("一句话总结") == 1


def test_message_tail_dedupe_drops_identical_last_sentence():
    from partner.events.report.presentation import _dedupe_message_tail

    out = _dedupe_message_tail("A 完成。B 完成。B 完成。")
    assert out.count("B 完成。") == 1

