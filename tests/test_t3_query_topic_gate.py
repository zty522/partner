"""T3 regression: retrieval queries and sources must follow the current request.

The real T3 job (job_5ee0a5b424cc4b4a) asked for RSI/coding-agent research but
received ultrasound queries because query planning called the shared action
executor and replayed a completed checkpoint from the old ultrasound project.
These tests keep the topic gate around the current request.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from partner.events.research import active_learning as module

T3_REQUEST = "检索并综述 2026 年 RSI（递归自我改进）在 coding agent 上的代表性工作与风险控制做法，给出 3 条要点。"
OLD_NOTES_AND_SCOPE = "旧项目：多物理场超声/生物力学/弹性成像与逆问题；四维超声；骶部软组织"


def _adapter(reply: str):
    class Adapter:
        def __init__(self):
            self.prompts: list[str] = []
            self.execute_task_calls = 0

        def chat(self, prompt: str, *, purpose: str = "chat"):
            self.prompts.append(prompt)
            return reply

        def execute_task(self, prompt: str):
            self.execute_task_calls += 1
            raise AssertionError("query planning must not enter shared action_execution")

    return Adapter()


def test_query_planning_uses_clean_chat_and_current_request_only():
    adapter = _adapter(json.dumps({
        "topic_terms": ["recursive self-improvement", "coding agent", "risk control"],
        "queries": [
            "recursive self-improvement coding agent",
            "coding agent risk control safety",
        ],
    }))
    rows = module._queries_from_project_scope(adapter, T3_REQUEST, "")
    assert rows == ["recursive self-improvement coding agent",
                    "coding agent risk control safety"]
    assert adapter.execute_task_calls == 0
    prompt = adapter.prompts[0]
    assert "当前用户请求" in prompt and "RSI" in prompt and "coding agent" in prompt
    assert "不要使用长期笔记" in prompt and "旧 checkpoint" in prompt
    assert "ultrasound" not in prompt.lower()


def test_off_topic_or_stale_queries_are_rejected_for_current_request():
    """Old ultrasound/soft-tissue queries cannot survive an RSI request."""
    reply = json.dumps({
        "topic_terms": ["ultrasound", "elastography"],
        "queries": [
            "ultrasound biomechanics elasticity imaging inverse problem",
            "soft tissue deformation ultrasound elastography inverse problem",
        ],
    })
    rows = module._queries_from_project_scope(_adapter(reply), T3_REQUEST, "")
    assert rows == ["rsi coding agent"]
    assert all("ultrasound" not in row.lower() for row in rows)


def test_clean_cjk_only_scope_still_allowed_for_current_ultrasound_project():
    reply = json.dumps({"topic_terms": ["ultrasound", "elastography"],
                        "queries": ["ultrasound elastography inverse problem"]})
    rows = module._queries_from_project_scope(
        _adapter(reply), "研究超声弹性成像", "项目书：超声、生物力学、逆问题")
    assert rows == ["ultrasound elastography inverse problem"]


def test_rsi_substring_in_ordinary_words_does_not_make_ultrasound_paper_relevant():
    terms = module._topic_terms(T3_REQUEST)
    assert "rsi" in terms
    ultrasound = {
        "title": "In vivo quantification of 3D displacement in sacral soft tissues: 2D US pressure ulcer assessment",
        "snippet": "version 1; first study. MRI and ultrasound measurements.",
    }
    assert module._paper_relevant(ultrasound, terms) is False
    relevant = {
        "title": "Recursive self-improvement for coding agents",
        "snippet": "self-improving agents with risk controls",
    }
    assert module._paper_relevant(relevant, terms) is True


def test_off_topic_retrieval_yields_no_sources_even_if_query_terms_drift(monkeypatch, tmp_path):
    rows = [
        {"title": "Ultrasound elastography inverse problem in soft tissue",
         "url": "https://arxiv.org/abs/2210.02210", "snippet": "sacral tissue; version 2; first trial",
         "published": "2022-10-05", "published_year": 2022},
    ]
    monkeypatch.setattr(module, "_arxiv_search", lambda query, max_results=5: [dict(row) for row in rows])
    monkeypatch.setattr(module, "_openalex_fallback_rows", lambda *a, **k: ([], {}))
    monkeypatch.setattr(module, "_crossref_fallback_rows", lambda *a, **k: ([], {}))
    ctx = SimpleNamespace(adapter=object(), workspace=str(tmp_path / "ws"),
                          working_dir=str(tmp_path / "work"), job_id="job_t3", request="")
    params = {"request": T3_REQUEST,
              # A drifted query must not widen the source relevance gate.
              "queries": ["ultrasound biomechanics elasticity imaging inverse problem"],
              "flow_id": "flow_t3"}
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    result = module.source_retrieve(ctx, params)
    out = result["semantic_output"]
    assert out["sources"] == []
    assert out["arxiv"]["relevance_filtered"] >= 1
    assert out.get("deep_read") == {}
    assert "ultrasound" not in json.dumps(out.get("synthesis") or {}, ensure_ascii=False).lower()
    assert "0 篇" in result.get("summary", "") or "过滤" in result.get("summary", "")


def test_admissible_source_gate_uses_boundaries_and_keeps_user_sources():
    terms = module._topic_terms(T3_REQUEST)
    sources = [
        {"url": "https://arxiv.org/abs/2210.02210",
         "title": "In vivo quantification of 3D displacement in sacral soft tissues",
         "snippet": "version 1; first study; ultrasound"},
        {"url": "https://arxiv.org/abs/2601.00001",
         "title": "Recursive self-improvement for coding agents",
         "snippet": "risk control and sandboxing"},
        {"url": "https://user.example/requested",
         "title": "Unrelated but explicitly requested", "user_requested": True},
    ]
    kept, rejected = module._admissible_source_rows(sources, terms)
    assert [row["url"] for row in kept] == [
        "https://arxiv.org/abs/2601.00001", "https://user.example/requested"]
    assert [row["url"] for row in rejected] == ["https://arxiv.org/abs/2210.02210"]


def test_bubble_claims_exclude_off_topic_sources_even_if_upstream_keeps_them():
    from partner.events.research.quality import synthesize_research
    params = {
        "request": T3_REQUEST,
        "flow_outputs": {"source_retrieve": {"semantic_output": {"sources": [
            {"url": "https://arxiv.org/abs/2210.02210",
             "title": "In vivo quantification of 3D displacement in sacral soft tissues",
             "snippet": "version 2; ultrasound; MRI", "source_kind": "paper"},
            {"url": "https://arxiv.org/abs/2601.00001",
             "title": "Recursive self-improvement for coding agents",
             "snippet": "risk control and sandboxing", "source_kind": "paper"},
        ]}}},
    }
    result = synthesize_research(None, params)
    table = result["semantic_output"]
    joined = json.dumps(table.get("claims") or [], ensure_ascii=False).lower()
    assert "ultrasound" not in joined and "sacral" not in joined
    assert "recursive self-improvement" in joined
    assert table.get("off_topic_filtered", 0) >= 1
