"""Regression: source_retrieve wires the OpenAlex fallback when arXiv yields nothing.

2026-12-09 实机 conv_8b97a13045e8：arXiv 两次 HTTP 429 后整轮零来源、只能 abstain。
这里用桩替换 arXiv / OpenAlex / HTTP 抓取，固定 source_retrieve 的兜底接线本身：
arXiv 零命中 + 有论文意图 → OpenAlex 兜底行进入 sources，统计如实写出。
"""
from __future__ import annotations

from types import SimpleNamespace

from partner.events.research import active_learning as module


def _ctx(tmp_path) -> SimpleNamespace:
    return SimpleNamespace(
        adapter=object(),
        workspace=str(tmp_path / "ws"),
        working_dir=str(tmp_path / "work"),
        job_id="job_fallback",
        request="",
    )


def _params() -> dict:
    return {
        "request": "调研 2026 年 RSI 在 coding agent 上的代表性论文与风险控制做法，给出 3 条要点",
        "queries": ["recursive self-improvement coding agent"],
        "flow_id": "flow_test",
    }


FAKE_ROWS = [
    {"title": "Recursive self-improvement for coding agents",
     "url": "https://doi.org/10.1234/on", "snippet": "self-improving agents",
     "published": "", "published_year": 2026},
    {"title": "Risk controls for self-improving coding agents",
     "url": "https://doi.org/10.1234/risk", "snippet": "guardrails",
     "published": "", "published_year": 2025},
]


def test_source_retrieve_uses_openalex_when_arxiv_returns_nothing(tmp_path, monkeypatch):
    import partner.runtime.source_evidence as evidence

    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(module, "_arxiv_search", lambda query, max_results=5: [])
    monkeypatch.setattr(module, "_openalex_search",
                        lambda query, max_results=5: [dict(row) for row in FAKE_ROWS])
    monkeypatch.setattr(module, "_crossref_fallback_rows",
                        lambda *args, **kwargs: ([], {"crossref_used": False}))

    def fake_fetch(url, directory):
        directory.mkdir(parents=True, exist_ok=True)
        return {"url": url, "final_url": url, "content_type": "text/html",
                "bytes": 120, "raw_path": str(directory / "raw.bin"),
                "text_path": str(directory / "text.txt"), "sha256": "",
                "text_sha256": "", "text_chars": 600}

    monkeypatch.setattr(evidence, "fetch", fake_fetch)

    result = module.source_retrieve(_ctx(tmp_path), _params())
    assert result["ok"] is True
    output = result["semantic_output"]
    assert output["arxiv"]["queries"] >= 1
    assert output["arxiv"]["openalex_queries"] >= 1
    assert output["arxiv"]["openalex_used"] is True
    assert [row["source_kind"] for row in output["sources"]] == ["paper", "paper"]
    assert {row["url"] for row in output["sources"]} == {
        "https://doi.org/10.1234/on", "https://doi.org/10.1234/risk"}
    assert "OpenAlex 兜底" in result["summary"]


def test_source_retrieve_records_openalex_failure_honestly(tmp_path, monkeypatch):
    import partner.runtime.source_evidence as evidence

    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(module, "_arxiv_search", lambda query, max_results=5: [])
    monkeypatch.setattr(module, "_openalex_search", lambda query, max_results=5: [])
    monkeypatch.setattr(module, "_crossref_fallback_rows",
                        lambda *args, **kwargs: ([], {"crossref_used": False}))
    monkeypatch.setattr(evidence, "fetch",
                        lambda url, directory: {"url": url, "text_path": "", "text_chars": 0})

    result = module.source_retrieve(_ctx(tmp_path), _params())
    output = result["semantic_output"]
    assert output["sources"] == []
    assert output["arxiv"]["openalex_queries"] >= 1
    assert output["arxiv"]["openalex_used"] is False
