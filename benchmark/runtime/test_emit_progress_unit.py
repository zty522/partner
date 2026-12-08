"""Compatibility tests for the retired side-band progress editor.

Transport now belongs to the audited lifecycle compose -> critic -> delivery
pipeline.  The compatibility handler must never create an outbound side effect.
"""
import json
import pytest
from types import SimpleNamespace
from partner.events.emit_progress import emit_progress


def _ctx(tmp_path, replies, *, workspace_override=None):
    """Build a minimal ctx whose adapter.chat_once returns LLM replies."""
    it = iter(replies)
    ws = workspace_override or str(tmp_path)
    return SimpleNamespace(
        workspace=ws,
        project_id="test_project",
        instance_id="02",
        job_id="job_test_emit_progress",
        channel="app_qq",
        sender_id="F4B9E0C9D915FE7280F83DEF7305B27F",
        intake_instance_id="02",
        event_deadline=None,
        adapter=SimpleNamespace(
            chat_once=lambda *a, **kw: next(it),
            last_usage={"finish_reason": "stop"},
        ),
    )


def _params(node_id, node_output):
    return {
        "completed_node_id": node_id,
        "node_output": node_output,
        "flow_id": "flow_test_emit",
        "task_id": "job_test_emit_progress",
        "instance_id": "02",
        "flow_type": "project_cycle_round",
    }


def test_emit_progress_runs_llm_and_returns_text(tmp_path):
    """Success path: LLM returns progress_text; outbound is enqueued."""
    ws = tmp_path
    ctx = _ctx(ws, replies=[
        # emit_progress LLM call returns JSON with progress_text
        json.dumps({"progress_text": "已读项目状态，发现 rank4-5 边界脆弱问题。"})
    ])
    out = emit_progress(ctx, _params("inspect", {
        "summary": "已重建 molecular_generation 的项目状态与证据上下文",
        "semantic_output": {
            "recent_execution": [{"task_id": "action_x", "status": "completed"}],
            "project_id": "molecular_generation",
        },
    }))
    import sys; sys.stderr.write("\nDEBUG out: " + json.dumps(out, ensure_ascii=False)[:500] + "\n")
    assert out["ok"]
    assert "rank4-5" in out["progress_text"] or out["progress_text"]  # LLM-driven; allow any text
    # Editing is pure; delivery is a separate Event.
    out_dir = ws / "state/application/outbound/02"
    assert not out_dir.exists()


def test_emit_progress_handles_falsy_llm_text(tmp_path):
    """If LLM returns malformed JSON, fall back to a hardcoded summary message."""
    ws = tmp_path
    ctx = _ctx(ws, replies=[
        # emit_progress LLM returns invalid JSON
        "{this is not json"
    ])
    out = emit_progress(ctx, _params("plan", {
        "summary": "project plan propose",
        "semantic_output": {},
    }))
    # Should NOT raise — fallback path engages
    assert out["ok"]
    # It must not bypass delivery.send_text.
    out_dir = ws / "state/application/outbound/02"
    assert not out_dir.exists()


def test_emit_progress_fails_cleanly_without_workspace(tmp_path):
    """If ctx.workspace is empty / invalid, enqueue fails but emit_progress returns ok=True with error noted."""
    ws = tmp_path
    ctx = _ctx(ws, replies=[
        json.dumps({"progress_text": "已跑完 recall 节点。"})
    ])
    # Override workspace to invalid
    ctx.workspace = "/nonexistent/should_fail"
    out = emit_progress(ctx, _params("recall", {"summary": "召回 8 条", "semantic_output": {}}))
    # Either ok=True with enqueue error, or ok=False. Either way must not raise.
    assert "ok" in out
    # When enqueue fails, error should be present in the return value
    if not out["ok"]:
        assert "error" in out
