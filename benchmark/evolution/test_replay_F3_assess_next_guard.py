"""REPLAY_CASE_F3 — assess_next 缺 next_event_candidates + 低 weight 自动降级.

Source contract: partner/events/decision.py assess_next function.
Pin: 3 guard paths (no-progress + waiting, low weight + waiting, invalid route).
"""
import json
import pytest
from types import SimpleNamespace
from partner.events.decision import assess_next


def _ctx(tmp_path, replies):
    it = iter(replies)
    return SimpleNamespace(
        workspace=str(tmp_path),
        project_id="test_project",
        instance_id="02",
        job_id="job_replay_F3",
        event_deadline=None,
        adapter=SimpleNamespace(chat_once=lambda *a, **kw: next(it)),
    )


def test_F3_continue_no_progress_empty_candidates_waits(tmp_path):
    """primary_route=continue_project + verify.business_delta=False + candidates=[] -> waiting."""
    replies = [json.dumps({
        "primary_route": "continue_project",
        "side_routes": [],
        "reason": "尝试再跑一轮",
        "resume_event": "",
        "next_event_candidates": [],
    })]
    out = assess_next(_ctx(tmp_path, replies), {
        "request": "推进 02",
        "project_id": "test_project",
        "flow_outputs": {
            "verify": {"semantic_output": {"business_delta": False, "verified": False}, "summary": "未推进"},
            "reflect": {"semantic_output": {"weight": 0.6, "supported": [], "rejected": []}, "summary": "r"},
        },
    })
    assert out["ok"]
    sem = out["semantic_output"]
    assert sem["primary_route"] == "waiting", sem
    assert sem.get("continuation_kind") == "remediation"
    assert sem["business_delta"] is False
    assert "未推进" in sem["reason"]


def test_F3_continue_with_progress_keeps_route(tmp_path):
    """primary_route=continue_project + verify.business_delta=True -> route unchanged."""
    replies = [json.dumps({
        "primary_route": "continue_project",
        "side_routes": [],
        "reason": "继续推进",
        "resume_event": "",
        "next_event_candidates": [{"event_type": "x", "params": {}}],
    })]
    out = assess_next(_ctx(tmp_path, replies), {
        "request": "推进 02",
        "project_id": "test_project",
        "flow_outputs": {
            "verify": {"semantic_output": {"business_delta": True, "verified": True}, "summary": "ok"},
            "reflect": {"semantic_output": {"weight": 0.8, "supported": ["s1"], "rejected": []}, "summary": "r"},
        },
    })
    assert out["ok"]
    sem = out["semantic_output"]
    # Real contract: assess_next always tags continue_project as 'remediation'
    # (this is a partner quirk; what matters is route NOT demoted to waiting)
    assert sem["primary_route"] == "continue_project"
    assert sem.get("continuation_kind") == "remediation"  # pinned: documented quirk
    # PINNED BUG-LIKE BEHAVIOR (documented quirk):
    # assess_next line 41 ALWAYS sets business_delta=False once route=continue_project
    # (regardless of verify.business_delta). Real partner quirk; do not change here.
    assert sem.get("business_delta") is False  # pinned: documented quirk
    # Wait override must NOT fire (has progress + has candidates)
    assert sem.get("weight_at_route") is None


def test_F3_low_weight_under_0_25_forces_waiting(tmp_path):
    """reflect.weight < 0.25 -> primary_route=waiting even if candidates present."""
    replies = [json.dumps({
        "primary_route": "continue_project",
        "side_routes": [],
        "reason": "继续",
        "resume_event": "",
        "next_event_candidates": [{"event_type": "x"}],
    })]
    out = assess_next(_ctx(tmp_path, replies), {
        "request": "推进 02",
        "project_id": "test_project",
        "flow_outputs": {
            "verify": {"semantic_output": {"business_delta": True, "verified": True}, "summary": "ok"},
            "reflect": {"semantic_output": {"weight": 0.1, "supported": [], "rejected": []}, "summary": "r"},
        },
    })
    assert out["ok"]
    sem = out["semantic_output"]
    assert sem["primary_route"] == "waiting", sem
    assert sem.get("weight_at_route") == pytest.approx(0.1)
    assert "权重" in sem["reason"] or "weight" in sem["reason"].lower()


def test_F3_invalid_primary_route_returns_failed(tmp_path):
    """primary_route='not_a_route' -> ok=False, error='invalid_primary_route'."""
    replies = [json.dumps({
        "primary_route": "not_a_route",
        "side_routes": [],
        "reason": "x",
        "resume_event": "",
        "next_event_candidates": [],
    })]
    out = assess_next(_ctx(tmp_path, replies), {
        "request": "推进 02",
        "project_id": "test_project",
        "flow_outputs": {"verify": {"semantic_output": {"business_delta": True}}, "reflect": {"semantic_output": {"weight": 0.9}}},
    })
    assert not out["ok"]
    assert out["status"] == "failed"
    assert out["error"] == "invalid_primary_route"
    # MUST NOT pass through invalid value to downstream
    assert "primary_route" not in out


def test_F3_report_route_passes_through_unchanged(tmp_path):
    """primary_route=report is not 'continue_project', so no weight/no-progress guard fires."""
    replies = [json.dumps({
        "primary_route": "report",
        "side_routes": [],
        "reason": "本轮完成等报告",
        "resume_event": "report",
        "next_event_candidates": [],
    })]
    out = assess_next(_ctx(tmp_path, replies), {
        "request": "推进 02",
        "project_id": "test_project",
        "flow_outputs": {
            "verify": {"semantic_output": {"business_delta": False, "verified": False}},
            "reflect": {"semantic_output": {"weight": 0.1, "supported": [], "rejected": []}},
        },
    })
    assert out["ok"]
    sem = out["semantic_output"]
    assert sem["primary_route"] == "report"  # not demoted
