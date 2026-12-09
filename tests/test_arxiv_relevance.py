"""Regression: arXiv retrieval must follow the topic, not medical imaging only."""
from partner.events.research.active_learning import (
    _arxiv_categories,
    _arxiv_search_url,
    _openalex_fallback_rows,
    _openalex_rows,
    _openalex_search_url,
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


def _reset_arxiv_cooldown(monkeypatch, module):
    monkeypatch.setattr(module, "_ARXIV_THROTTLE_UNTIL", 0.0)


def test_arxiv_feed_backoff_is_bounded(monkeypatch):
    import time
    import urllib.error
    import urllib.request

    from partner.events.research import active_learning as module

    _reset_arxiv_cooldown(monkeypatch, module)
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


# ---------------------------------------------------------------------------
# (2026-12-09) 429 cooldown + OpenAlex paper fallback
# ---------------------------------------------------------------------------

def test_arxiv_opens_cooldown_after_429_and_stops_retrying(monkeypatch):
    import time
    import urllib.error
    import urllib.request

    from partner.events.research import active_learning as module

    _reset_arxiv_cooldown(monkeypatch, module)
    calls = {"n": 0}

    def fake_urlopen(*args, **kwargs):
        calls["n"] += 1
        raise urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    assert module._fetch_arxiv_feed("https://export.arxiv.org/api/query?test") == ""
    attempts = calls["n"]
    assert attempts >= 1
    assert module._arxiv_throttle_active() is True
    # Second call inside the cooldown must not hit the network again.
    assert module._fetch_arxiv_feed("https://export.arxiv.org/api/query?other") == ""
    assert calls["n"] == attempts


def test_openalex_search_url_targets_works_search():
    url = _openalex_search_url("recursive self-improvement coding agent", 5)
    assert url.startswith("https://api.openalex.org/works?")
    assert "search=recursive+self-improvement+coding+agent" in url
    assert "per-page=5" in url
    assert "abstract_inverted_index" in url


def test_openalex_rows_parse_works_payload():
    payload = {"results": [
        {
            "id": "https://openalex.org/W1",
            "doi": "https://doi.org/10.1234/abc",
            "title": "Recursive self-improvement for coding agents",
            "publication_year": 2026,
            "abstract_inverted_index": {"We": [0], "study": [1], "coding": [2], "agents": [3]},
        },
        {"id": "W2", "title": "", "publication_year": 2025},
    ]}
    rows = _openalex_rows(payload, 5)
    assert len(rows) == 1
    assert rows[0]["url"] == "https://doi.org/10.1234/abc"
    assert rows[0]["published_year"] == 2026
    assert rows[0]["snippet"] == "We study coding agents"
    assert _openalex_rows("{not json", 5) == []


def test_openalex_rows_build_url_from_openalex_id():
    rows = _openalex_rows({"results": [{"id": "W42", "title": "Agent safety"}]}, 5)
    assert rows[0]["url"] == "https://openalex.org/W42"


def test_openalex_fallback_applies_topic_gate(monkeypatch):
    from partner.events.research import active_learning as module

    rows = [
        {"title": "Recursive self-improvement for coding agents",
         "url": "https://doi.org/10.1234/on", "snippet": ""},
        {"title": "A survey of medical image segmentation",
         "url": "https://doi.org/10.1234/off", "snippet": ""},
    ]
    monkeypatch.setattr(module, "_openalex_search",
                        lambda query, max_results=5: list(rows))
    terms = module._topic_terms("recursive self-improvement coding agent")
    found, stats = _openalex_fallback_rows(["recursive self-improvement"], terms)
    assert [row["url"] for row in found] == ["https://doi.org/10.1234/on"]
    assert stats["openalex_queries"] == 1
    assert stats["openalex_relevance_filtered"] == 1
    assert stats["openalex_kept"] == 1
    assert stats["openalex_used"] is True


def test_openalex_fallback_degrades_quietly(monkeypatch):
    from partner.events.research import active_learning as module

    monkeypatch.setattr(module, "_openalex_search",
                        lambda query, max_results=5: [])
    found, stats = _openalex_fallback_rows(["coding agent"], set())
    assert found == []
    assert stats["openalex_used"] is False
    assert stats["openalex_kept"] == 0
