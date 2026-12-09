"""Regression: arXiv retrieval must follow the topic, not medical imaging only."""
from partner.events.research.active_learning import (
    _arxiv_categories,
    _arxiv_search_url,
    _paper_relevant,
    _topic_terms,
)


def test_coding_agent_queries_use_ai_categories():
    assert _arxiv_categories("recursive self-improvement for coding agents") == [
        "cs.AI", "cs.CL", "cs.SE", "cs.LG",
    ]
    url = _arxiv_search_url("harness for coding agent", 5)
    assert url.startswith("https://export.arxiv.org/api/query?search_query=all:")
    assert "cat:cs.AI" in url
    assert "cat:cs.CV" not in url


def test_medical_queries_keep_imaging_categories():
    assert _arxiv_categories("medical image segmentation with ct") == [
        "cs.CV", "eess.IV", "physics.med-ph",
    ]


def test_topic_terms_cover_rsi_and_coding_agents():
    terms = _topic_terms("调研 2026 年递归自我改进 RSI 在 coding agent 上的进展")
    assert {"rsi", "recursive self-improvement", "coding agent"} & terms


def test_paper_relevance_filters_off_topic():
    terms = _topic_terms("recursive self-improvement coding agent")
    assert _paper_relevant(
        {"title": "Recursive self-improvement for coding agents", "snippet": ""}, terms)
    assert not _paper_relevant(
        {"title": "A survey of medical image segmentation", "snippet": ""}, terms)
    # No topic terms means no filtering.
    assert _paper_relevant({"title": "anything"}, set())


def test_arxiv_feed_backoff_is_bounded(monkeypatch):
    import time
    import urllib.error
    import urllib.request

    from partner.events.research import active_learning as module

    calls = {"n": 0}
    sleeps: list[float] = []

    def fake_urlopen(*args, **kwargs):
        calls["n"] += 1
        raise urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "sleep", lambda seconds: sleeps.append(seconds))
    assert module._fetch_arxiv_feed("https://export.arxiv.org/api/query?test") == ""
    assert calls["n"] <= 3
    # Never stall a flow: each backoff is bounded, empty-feed retries stay small.
    assert sleeps and all(0 < seconds <= 20 for seconds in sleeps)
