"""Quick-profile gates: bounded local actions must not call the model or wait
for a background receipt."""

from __future__ import annotations

from types import SimpleNamespace

from partner.events import project
from partner.events.report import presentation
from partner.events.research import supervision


def _quick_params(**extra):
    params = {"intent_contract": {"profile": "quick", "request": "读取工作区根目录，列出前 5 个条目"}}
    params.update(extra)
    return params


def test_round_plan_quick_is_deterministic(tmp_path):
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_test", round_plan=None,
                          note_injection="")
    out = supervision.round_plan(ctx, _quick_params(round=1))
    assert out["ok"] is True
    assert out["semantic_output"]["model_usage"]["model_calls"] == 0
    assert out["semantic_output"]["model_usage"]["source"] == "routing.quick_round_plan"
    assert out["files"][0].endswith("round_001.json")


def test_message_critic_quick_passes_through(monkeypatch):
    def _boom(ctx, params):  # noqa: ANN001 - must not be called
        raise AssertionError("critic LLM must not run for quick profile")

    monkeypatch.setattr(presentation, "_message_critic_impl", _boom)
    out = presentation.message_critic(None, _quick_params(previous={"message": "已读取 5 个条目"}))
    assert out["status"] == "completed"
    assert out["semantic_output"]["critic_skipped"] is True


def test_outcome_reflect_quick_is_deterministic():
    params = _quick_params(previous={"semantic_output": {"business_delta": True,
                                                         "evidence": [{"path": "state/x.json"}]}})
    out = project.outcome_reflect(None, params)
    assert out["ok"] is True
    assert out["semantic_output"]["business_delta"] is True
    assert out["semantic_output"]["evidence_refs"] == ["state/x.json"]
    assert out["semantic_output"]["prediction_vs_actual"] == []


def test_action_execute_quick_runs_inline(monkeypatch):
    calls = {}

    def _inline(ctx, params):  # noqa: ANN001
        calls["inline"] = True
        return {"ok": True, "status": "completed", "business_delta": True}

    monkeypatch.setattr(project, "action_execute_inline", _inline)
    ctx = SimpleNamespace(adapter=object())
    out = project.action_execute(ctx, _quick_params())
    assert calls.get("inline") is True
    assert out["business_delta"] is True


def test_notes_promote_quick_skips_model(monkeypatch):
    from partner.events import notes

    def _boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("notes promotion LLM must not run for quick profile")

    monkeypatch.setattr(notes, "call_model", _boom)
    out = notes.notes_promote(None, _quick_params())
    assert out["ok"] is True
    assert out["semantic_output"]["skipped"] is True


def test_lesson_extract_quick_skips_model(monkeypatch):
    from partner.events import memory

    def _boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("lesson LLM must not run for quick profile")

    monkeypatch.setattr(memory, "call_model", _boom)
    handler = memory.semantic_llm("lesson")
    out = handler(None, _quick_params())
    assert out["semantic_output"]["skipped"] is True
    assert out["files"] == []


def test_report_decision_quick_is_deterministic():
    from partner.events import cycle

    out = cycle.report_decision(None, _quick_params())
    assert out["ok"] is True
    assert out["semantic_output"]["report_requested"] is False


def test_notes_promote_research_turn_skips_project_ledger(monkeypatch, tmp_path):
    from partner.events import notes

    def _boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("research turn must not run the note-promotion LLM")

    monkeypatch.setattr(notes, "call_model", _boom)
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_research")
    out = notes.notes_promote(ctx, {
        "intent_contract": {"profile": "deep", "research_intent": True,
                            "request": "阅读 external/ 里的论文并比较"},
    })
    assert out["ok"] is True
    assert out["semantic_output"]["skipped"] is True
    assert "research turn" in out["semantic_output"]["reason"]


def test_round_plan_research_turn_is_deterministic(tmp_path):
    params = {
        "intent_contract": {
            "profile": "deep", "research_intent": True,
            "request": "阅读 external/ 里的论文并比较",
            "precomputed_plan": ["读取 external/ 目录", "比较论文并给出结论"],
        },
        "round": 1,
    }
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_research_plan")
    out = supervision.round_plan(ctx, params)
    assert out["semantic_output"]["model_usage"]["model_calls"] == 0
    assert out["semantic_output"]["model_usage"]["source"] == "routing.research_round_plan"
    assert out["semantic_output"]["acceptance_criteria"][:2] == ["读取 external/ 目录", "比较论文并给出结论"]
    assert out["files"][0].endswith("round_001.json")
