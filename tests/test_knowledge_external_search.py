"""Unit tests for the multi-source external literature client.

All HTTP is mocked through the injectable transport; nothing here touches the
network.  Covers adapter parsing for the canonical provider payloads, unified
schema, dedupe, deterministic scoring, query building, rate limiting, 429
Retry-After/backoff, retry cap, timeout, per-source isolation, cache TTL/disk,
offline fallback, optional web adapter off-by-default, citation formatting and
CJK/English queries.
"""
from __future__ import annotations

import json
import os
import urllib.parse

import pytest

from partner.knowledge import external_search as es

# ---------------------------------------------------------------------------
# Fixtures and canonical provider payloads
# ---------------------------------------------------------------------------


def _http(body, status=200, headers=None):
    if isinstance(body, (dict, list)):
        body = json.dumps(body)
    if isinstance(body, str):
        body = body.encode("utf-8")
    return es.HttpResponse(status=status, body=body, headers=headers or {})


def _transport(routes, calls=None):
    """Dispatch by hostname; optional list records every request."""

    def transport(url, headers, timeout, body=None):
        if calls is not None:
            calls.append({"url": url, "headers": dict(headers), "timeout": timeout, "body": body})
        host = urllib.parse.urlparse(url).netloc
        handler = routes.get(host)
        if handler is None:
            raise AssertionError(f"unexpected host: {host}")
        if callable(handler):
            return handler(url, headers, timeout, body)
        return handler

    return transport


def _sequence(*responses):
    iterator = iter(responses)

    def handler(url, headers, timeout, body=None):
        return next(iterator)

    return handler


ARXIV_ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2401.00001v1</id>
    <published>2024-01-02T00:00:00Z</published>
    <title>Retrieval Augmented Generation for Robust Research Agents</title>
    <summary>We study retrieval augmented generation for research agents.
      RAG helps agents use external evidence.</summary>
    <author><name>Ada Lovelace</name></author>
    <author><name>Alan Turing</name></author>
    <arxiv:journal_ref>Journal of Agents 3(1)</arxiv:journal_ref>
    <arxiv:doi>10.5555/arxiv.1</arxiv:doi>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2401.00002v1</id>
    <published>2023-05-01T00:00:00Z</published>
    <title>A Different Topic on Databases</title>
    <summary>Indexes and joins.</summary>
    <author><name>Grace Hopper</name></author>
  </entry>
</feed>
"""

CROSSREF_PAYLOAD = {
    "message": {
        "items": [
            {
                "DOI": "10.1000/rag-1",
                "title": ["Retrieval Augmented Generation for Robust Research Agents"],
                "author": [
                    {"given": "Ada", "family": "Lovelace"},
                    {"given": "Alan", "family": "Turing"},
                ],
                "issued": {"date-parts": [[2024]]},
                "abstract": "<jats:p>We study retrieval augmented generation for research agents.</jats:p>",
                "URL": "https://doi.org/10.1000/rag-1",
                "container-title": ["Journal of Agents"],
                "type": "journal-article",
                "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/"}],
                "is-referenced-by-count": 12,
            },
            {
                "DOI": "10.1000/other",
                "title": ["Databases and Indexes"],
                "author": [{"given": "Grace", "family": "Hopper"}],
                "issued": {"date-parts": [[2023]]},
                "abstract": "Indexes and joins.",
                "URL": "https://doi.org/10.1000/other",
                "container-title": ["DB Journal"],
                "type": "journal-article",
            },
        ]
    }
}

OPENALEX_PAYLOAD = {
    "results": [
        {
            "id": "https://openalex.org/W1",
            "doi": "https://doi.org/10.2000/oa-1",
            "title": "Retrieval Augmented Generation for Robust Research Agents",
            "publication_year": 2024,
            "authorships": [{"author": {"display_name": "Ada Lovelace"}}],
            "primary_location": {
                "source": {"display_name": "Journal of Agents"},
                "landing_page_url": "https://example.org/rag",
                "license": "cc-by",
            },
            "abstract_inverted_index": {
                "We": [0], "study": [1], "retrieval": [2], "augmented": [3],
                "generation": [4], "for": [5], "research": [6], "agents": [7],
            },
            "cited_by_count": 25,
            "type": "article",
        },
        {
            "id": "https://openalex.org/W2",
            "title": "Databases and Indexes",
            "publication_year": 2023,
            "authorships": [{"author": {"display_name": "Grace Hopper"}}],
            "primary_location": {
                "source": {"display_name": "DB Journal"},
                "landing_page_url": "https://example.org/db",
            },
            "cited_by_count": 1,
            "type": "article",
        },
    ]
}

S2_PAYLOAD = {
    "total": 2,
    "data": [
        {
            "paperId": "p1",
            "title": "Retrieval Augmented Generation for Robust Research Agents",
            "authors": [{"name": "Ada Lovelace"}],
            "year": 2024,
            "url": "https://www.semanticscholar.org/paper/p1",
            "abstract": "We study retrieval augmented generation for research agents.",
            "externalIds": {"DOI": "10.1000/rag-1"},
            "venue": "Journal of Agents",
            "citationCount": 30,
            "publicationTypes": ["JournalArticle"],
            "openAccessPdf": {"url": "https://example.org/rag.pdf", "license": "CC BY"},
        },
        {
            "paperId": "p2",
            "title": "Neural Retrieval for Scientific Literature",
            "authors": [{"name": "Katherine Johnson"}],
            "year": 2025,
            "url": "https://www.semanticscholar.org/paper/p2",
            "abstract": "Neural retrieval for scientific literature and research agents.",
            "externalIds": {"DOI": "10.3000/s2-2"},
            "venue": "S2 Venue",
            "citationCount": 5,
            "publicationTypes": ["Conference"],
            "openAccessPdf": {},
        },
    ],
}

REQUIRED_RECORD_FIELDS = {
    "title", "authors", "year", "venue", "url", "doi", "abstract", "source",
    "score", "retrieved_at", "query", "id", "type", "license", "citation_count",
    "also_in",
}

_ENV_VARS = (
    "S2_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "PARTNER_RESEARCH_EMAIL",
    "OPENALEX_MAILTO", "CROSSREF_MAILTO", "PARTNER_WEB_SEARCH_URL",
    "PARTNER_WEB_SEARCH_KEY", "PARTNER_EXTERNAL_SEARCH_TIMEOUT",
    "PARTNER_EXTERNAL_SEARCH_RETRIES", "PARTNER_EXTERNAL_SEARCH_LIMIT",
    "PARTNER_EXTERNAL_SEARCH_CACHE_TTL",
    "PARTNER_EXTERNAL_SEARCH_CACHE_MAX_ENTRIES",
)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    es.reset_cache()
    es.reset_rate_limits()
    monkeypatch.setattr(es, "_sleep", lambda seconds: None)
    monkeypatch.setattr(es, "_monotonic", lambda: 1000.0)
    monkeypatch.setattr(es, "_wall_clock", lambda: 1_700_000_000.0)
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    yield
    es.reset_cache()
    es.reset_rate_limits()


# ---------------------------------------------------------------------------
# Adapter parsing + unified schema
# ---------------------------------------------------------------------------


def test_multi_source_search_unifies_and_dedupes_all_four_providers():
    calls: list[dict] = []
    transport = _transport(
        {
            "export.arxiv.org": _http(ARXIV_ATOM),
            "api.crossref.org": _http(CROSSREF_PAYLOAD),
            "api.openalex.org": _http(OPENALEX_PAYLOAD),
            "api.semanticscholar.org": _http(S2_PAYLOAD),
        },
        calls,
    )
    response = es.search_external(
        "retrieval augmented generation",
        sources=("arxiv", "crossref", "openalex", "semantic_scholar"),
        limit=10,
        transport=transport,
        reference_year=2026,
    )
    json.dumps(response)  # JSON-serializable
    assert response["ok"] is True
    assert response["degraded"] is False
    assert response["errors"] == {}
    assert response["fallback"] == ""
    assert response["offline"] is False
    assert response["cache"]["hit"] is False
    assert response["count"] == len(response["results"]) == 4

    rag = [row for row in response["results"]
           if row["title"].startswith("Retrieval Augmented Generation")]
    assert len(rag) == 1
    record = rag[0]
    assert REQUIRED_RECORD_FIELDS <= set(record)
    assert record["source"] in {"arxiv", "crossref", "openalex", "semantic_scholar"}
    assert {record["source"], *record["also_in"]} == {
        "arxiv", "crossref", "openalex", "semantic_scholar"}
    assert set(record["also_in"]) == {
        "arxiv", "crossref", "openalex", "semantic_scholar"} - {record["source"]}
    assert record["authors"]
    assert "Ada Lovelace" in record["authors"]
    assert record["year"] == 2024
    assert record["query"] == "retrieval augmented generation"
    assert record["retrieved_at"].endswith("Z")
    assert 0.0 < record["score"] <= 1.0
    assert record["doi"].startswith("10.")
    assert record["url"].startswith("https://")

    # DOI dedupe: S2 and Crossref share 10.1000/rag-1; the winner carries the
    # other source in also_in.  The merged "Databases and Indexes" record keeps
    # Crossref's DOI even when the OpenAlex record (no DOI) wins the title merge.
    assert len({row["doi"] for row in response["results"] if row["doi"]}) == 3

    receipts = {row["provider"]: row for row in response["provider_receipts"]}
    assert set(receipts) == {"arxiv", "crossref", "openalex", "semantic_scholar"}
    assert all(row["status"] == "ready" for row in receipts.values())
    assert all(row["rows"] > 0 for row in receipts.values())

    plan = response["query_plan"]
    assert isinstance(plan, dict)
    assert "retrieval" in plan["ascii_terms"]
    assert 'all:"retrieval"' in plan["source_params"]["arxiv"]["search_query"]
    assert "AND" in plan["source_params"]["arxiv"]["search_query"]

    by_host = {urllib.parse.urlparse(call["url"]).netloc: call for call in calls}
    assert set(by_host) == {
        "export.arxiv.org", "api.crossref.org", "api.openalex.org",
        "api.semanticscholar.org"}
    crossref_params = urllib.parse.parse_qs(urllib.parse.urlparse(by_host["api.crossref.org"]["url"]).query)
    assert crossref_params["rows"] == ["10"]
    assert "DOI" in crossref_params["select"][0]
    openalex_params = urllib.parse.parse_qs(urllib.parse.urlparse(by_host["api.openalex.org"]["url"]).query)
    assert openalex_params["per-page"] == ["10"]
    s2_params = urllib.parse.parse_qs(urllib.parse.urlparse(by_host["api.semanticscholar.org"]["url"]).query)
    assert s2_params["limit"] == ["10"]
    assert "externalIds" in s2_params["fields"][0]
    arxiv_params = urllib.parse.parse_qs(urllib.parse.urlparse(by_host["export.arxiv.org"]["url"]).query)
    assert arxiv_params["max_results"] == ["10"]


def test_arxiv_adapter_parses_atom_fields():
    transport = _transport({"export.arxiv.org": _http(ARXIV_ATOM)})
    response = es.search_external(
        "retrieval augmented generation", sources=("arxiv",), limit=2,
        transport=transport, retries=0, reference_year=2026,
    )
    assert response["ok"] is True
    first = response["results"][0]
    assert first["title"] == "Retrieval Augmented Generation for Robust Research Agents"
    assert first["authors"] == ["Ada Lovelace", "Alan Turing"]
    assert first["year"] == 2024
    assert first["venue"] == "Journal of Agents 3(1)"
    assert first["url"] == "https://arxiv.org/abs/2401.00001v1"
    assert first["doi"] == "10.5555/arxiv.1"
    assert first["source"] == "arxiv"
    assert first["type"] == "preprint"
    assert "\n" not in first["abstract"] and "external evidence" in first["abstract"]
    assert first["citation_count"] is None
    second = response["results"][1]
    assert second["title"] == "A Different Topic on Databases"
    assert second["year"] == 2023
    assert second["doi"] == ""


def test_crossref_adapter_parses_metadata():
    transport = _transport({"api.crossref.org": _http(CROSSREF_PAYLOAD)})
    response = es.search_external(
        "retrieval augmented generation", sources=("crossref",), limit=5,
        transport=transport, retries=0, reference_year=2026,
    )
    assert response["ok"] is True
    first = response["results"][0]
    assert first["source"] == "crossref"
    assert first["title"] == "Retrieval Augmented Generation for Robust Research Agents"
    assert first["authors"] == ["Ada Lovelace", "Alan Turing"]
    assert first["year"] == 2024
    assert first["venue"] == "Journal of Agents"
    assert first["doi"] == "10.1000/rag-1"
    assert first["url"] == "https://doi.org/10.1000/rag-1"
    assert "jats" not in first["abstract"].lower()
    assert "retrieval augmented generation" in first["abstract"]
    assert first["type"] == "journal-article"
    assert first["license"].endswith("by/4.0/")
    assert first["citation_count"] == 12


def test_openalex_adapter_reconstructs_abstract():
    transport = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)})
    response = es.search_external(
        "retrieval augmented generation", sources=("openalex",), limit=5,
        transport=transport, retries=0, reference_year=2026,
    )
    assert response["ok"] is True
    first = response["results"][0]
    assert first["source"] == "openalex"
    assert first["authors"] == ["Ada Lovelace"]
    assert first["venue"] == "Journal of Agents"
    assert first["license"] == "cc-by"
    assert first["citation_count"] == 25
    assert first["type"] == "article"
    assert first["doi"] == "10.2000/oa-1"
    assert first["url"] == "https://example.org/rag"
    assert first["abstract"] == "We study retrieval augmented generation for research agents"


def test_semantic_scholar_adapter_parses_papers():
    transport = _transport({"api.semanticscholar.org": _http(S2_PAYLOAD)})
    response = es.search_external(
        "retrieval augmented generation", sources=("semantic_scholar",), limit=5,
        transport=transport, retries=0, reference_year=2026,
    )
    assert response["ok"] is True
    first = response["results"][0]
    assert first["source"] == "semantic_scholar"
    assert first["title"] == "Retrieval Augmented Generation for Robust Research Agents"
    assert first["authors"] == ["Ada Lovelace"]
    assert first["venue"] == "Journal of Agents"
    assert first["doi"] == "10.1000/rag-1"
    assert first["url"] == "https://www.semanticscholar.org/paper/p1"
    assert first["citation_count"] == 30
    assert first["type"] == "journalarticle"
    assert first["license"] == "CC BY"


def test_dedupe_by_doi_with_different_titles():
    crossref = {
        "message": {"items": [{
            "DOI": "10.9999/shared", "title": ["Retrieval Augmented Generation: A Survey"],
            "author": [{"given": "Ada", "family": "Lovelace"}],
            "issued": {"date-parts": [[2024]]}, "URL": "https://doi.org/10.9999/shared",
            "container-title": ["Survey Journal"], "type": "journal-article",
        }]}}
    openalex = {"results": [{
        "id": "https://openalex.org/W9", "doi": "https://doi.org/10.9999/shared",
        "title": "Retrieval-Augmented Generation Survey", "publication_year": 2024,
        "authorships": [{"author": {"display_name": "Ada Lovelace"}}],
        "primary_location": {"landing_page_url": "https://example.org/survey"},
        "cited_by_count": 3, "type": "article",
    }]}
    transport = _transport({
        "api.crossref.org": _http(crossref),
        "api.openalex.org": _http(openalex),
    })
    response = es.search_external(
        "retrieval augmented generation", sources=("crossref", "openalex"),
        transport=transport, retries=0, reference_year=2026,
    )
    assert response["count"] == 1
    record = response["results"][0]
    assert {record["source"], *record["also_in"]} == {"crossref", "openalex"}
    assert record["doi"] == "10.9999/shared"


def test_limit_truncates_and_scores_relevance():
    transport = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)})
    response = es.search_external(
        "retrieval augmented generation", sources=("openalex",), limit=1,
        transport=transport, retries=0, reference_year=2026,
    )
    assert response["count"] == 1
    assert response["results"][0]["title"].startswith("Retrieval Augmented Generation")


def test_scoring_is_deterministic_and_rewards_overlap_recency_citations_weight():
    base = {
        "title": "Retrieval augmented generation for agents",
        "abstract": "retrieval augmented generation",
        "year": 2024, "citation_count": 0, "source": "openalex",
    }
    keywords = ["retrieval", "augmented"]
    relevant = es.score_record(base, keywords, reference_year=2026)
    irrelevant = es.score_record(
        {**base, "title": "Databases and indexes", "abstract": "indexes"}, keywords,
        reference_year=2026)
    recent = es.score_record({**base, "year": 2026}, keywords, reference_year=2026)
    old = es.score_record({**base, "year": 2010}, keywords, reference_year=2026)
    cited = es.score_record({**base, "citation_count": 500}, keywords, reference_year=2026)
    uncited = es.score_record(base, keywords, reference_year=2026)
    arxiv = es.score_record({**base, "source": "arxiv"}, keywords, reference_year=2026)
    web = es.score_record({**base, "source": "web"}, keywords, reference_year=2026)
    assert relevant > irrelevant
    assert recent > old
    assert cited > uncited
    assert arxiv > web
    assert es.score_record(base, keywords, reference_year=2026) == uncited


def test_tie_breakers_are_stable():
    openalex = {"results": [
        {"id": "https://openalex.org/W2", "title": "Beta Study of Indexes",
         "publication_year": 2020, "cited_by_count": 0,
         "primary_location": {"landing_page_url": "https://example.org/beta"}, "type": "article"},
        {"id": "https://openalex.org/W1", "title": "Alpha Study of Indexes",
         "publication_year": 2020, "cited_by_count": 0,
         "primary_location": {"landing_page_url": "https://example.org/alpha"}, "type": "article"},
    ]}
    transport = _transport({"api.openalex.org": _http(openalex)})
    response = es.search_external(
        "unrelatedterm", sources=("openalex",), transport=transport, retries=0, reference_year=2026)
    assert [row["title"] for row in response["results"]] == [
        "Alpha Study of Indexes", "Beta Study of Indexes"]


# ---------------------------------------------------------------------------
# Query building / CJK
# ---------------------------------------------------------------------------


def test_query_plan_extracts_year_range_and_per_source_queries():
    plan = es.build_query_plan("调研 2020-2023 年 retrieval augmented generation 的论文")
    assert plan["year_from"] == 2020 and plan["year_to"] == 2023
    assert "retrieval" in plan["ascii_terms"]
    assert "2020" not in plan["search_text"] and "2023" not in plan["search_text"]
    params = plan["source_params"]
    assert params["arxiv"]["search_query"] == (
        'all:"retrieval" AND all:"augmented" AND all:"generation"')
    assert "from-pub-date:2020-01-01" in params["crossref"]["filter"]
    assert "until-pub-date:2023-12-31" in params["crossref"]["filter"]
    assert "from_publication_date:2020-01-01" in params["openalex"]["filter"]
    assert "to_publication_date:2023-12-31" in params["openalex"]["filter"]
    assert params["semantic_scholar"]["year"] == "2020-2023"


def test_query_plan_since_and_before_constraints():
    since = es.build_query_plan("since 2021 agent memory")
    assert since["year_from"] == 2021 and since["year_to"] is None
    assert since["source_params"]["semantic_scholar"]["year"] == "2021-"
    before = es.build_query_plan("before 2020 surveys of retrieval")
    assert before["year_from"] is None and before["year_to"] == 2019
    assert before["source_params"]["crossref"]["filter"] == "until-pub-date:2019-12-31"
    explicit = es.build_query_plan("2020 retrieval", year_from=2022, year_to=2024)
    assert explicit["year_from"] == 2022 and explicit["year_to"] == 2024


def test_query_plan_handles_cjk_only_and_mixed_queries():
    cjk = es.build_query_plan("大语言模型智能体 文献", sources=("crossref", "openalex"))
    assert cjk["language"] == "cjk"
    assert cjk["keywords"]
    assert "大语言模型智能体" in cjk["search_text"]
    assert cjk["source_params"]["crossref"]["query.bibliographic"] == cjk["search_text"]
    assert "crossref" in cjk["source_params"] and "openalex" in cjk["source_params"]

    mixed = es.build_query_plan("transformer 长上下文 memory", sources=("arxiv",))
    assert mixed["language"] == "mixed"
    assert "transformer" in mixed["ascii_terms"]
    assert mixed["cjk_terms"]
    assert 'all:"transformer"' in mixed["source_params"]["arxiv"]["search_query"]


def test_cjk_query_executes_with_encoded_provider_query():
    calls: list[dict] = []
    transport = _transport({"api.crossref.org": _http(CROSSREF_PAYLOAD)}, calls)
    response = es.search_external(
        "大语言模型智能体 文献", sources=("crossref",), transport=transport,
        retries=0, reference_year=2026,
    )
    assert response["ok"] is True
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]["url"]).query)
    assert "大语言模型智能体" in query["query.bibliographic"][0]


# ---------------------------------------------------------------------------
# Reliability: rate limit, 429, retries, timeouts, isolation
# ---------------------------------------------------------------------------


def test_rate_limit_spaces_repeated_requests(monkeypatch):
    monkeypatch.setitem(es.SOURCE_MIN_INTERVALS, "crossref", 2.5)
    clock = {"t": 500.0}
    sleeps: list[float] = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock["t"] += seconds

    monkeypatch.setattr(es, "_monotonic", lambda: clock["t"])
    monkeypatch.setattr(es, "_sleep", fake_sleep)
    calls: list[dict] = []
    transport = _transport({"api.crossref.org": _http(CROSSREF_PAYLOAD)}, calls)
    es.search_external("retrieval augmented generation", sources=("crossref",), limit=2,
                       transport=transport, retries=0, reference_year=2026)
    es.reset_cache()
    es.search_external("retrieval augmented generation", sources=("crossref",), limit=2,
                       transport=transport, retries=0, reference_year=2026)
    assert len(calls) == 2
    assert any(abs(seconds - 2.5) < 1e-6 for seconds in sleeps)


def test_429_honours_retry_after_then_succeeds(monkeypatch):
    monkeypatch.setitem(es.SOURCE_MIN_INTERVALS, "arxiv", 0.0)
    sleeps: list[float] = []
    monkeypatch.setattr(es, "_sleep", lambda seconds: sleeps.append(seconds))
    calls: list[dict] = []
    transport = _transport(
        {"export.arxiv.org": _sequence(
            _http("", status=429, headers={"Retry-After": "2"}),
            _http(ARXIV_ATOM),
        )},
        calls,
    )
    response = es.search_external(
        "retrieval augmented generation", sources=("arxiv",), transport=transport, retries=2)
    assert len(calls) == 2
    assert sleeps == [2.0]
    assert response["ok"] is True
    assert response["errors"] == {}
    assert response["provider_receipts"][0]["attempts"] == 2


def test_retry_after_is_clamped(monkeypatch):
    monkeypatch.setitem(es.SOURCE_MIN_INTERVALS, "arxiv", 0.0)
    sleeps: list[float] = []
    monkeypatch.setattr(es, "_sleep", lambda seconds: sleeps.append(seconds))
    transport = _transport(
        {"export.arxiv.org": _sequence(
            _http("", status=429, headers={"Retry-After": "999"}),
            _http(ARXIV_ATOM),
        )}
    )
    response = es.search_external(
        "retrieval augmented generation", sources=("arxiv",), transport=transport, retries=1)
    assert response["ok"] is True
    assert sleeps == [es.MAX_RETRY_AFTER]


def test_retry_cap_and_backoff_are_bounded(monkeypatch):
    monkeypatch.setitem(es.SOURCE_MIN_INTERVALS, "crossref", 0.0)
    sleeps: list[float] = []
    monkeypatch.setattr(es, "_sleep", lambda seconds: sleeps.append(seconds))
    calls: list[dict] = []
    transport = _transport({"api.crossref.org": _http("", status=429)}, calls)
    response = es.search_external(
        "retrieval augmented generation", sources=("crossref",), transport=transport, retries=2)
    assert len(calls) == 3
    assert sleeps == [0.5, 1.0]
    assert response["ok"] is False
    assert response["degraded"] is True
    error = response["errors"]["crossref"]
    assert error["code"] == "rate_limited"
    assert error["attempts"] == 3
    assert response["provider_receipts"][0]["status"] == "throttled"


def test_timeout_is_isolated_and_bounded(monkeypatch):
    monkeypatch.setitem(es.SOURCE_MIN_INTERVALS, "openalex", 0.0)
    sleeps: list[float] = []
    monkeypatch.setattr(es, "_sleep", lambda seconds: sleeps.append(seconds))
    calls: list[dict] = []

    def timeout(url, headers, timeout, body=None):
        calls.append(url)
        raise TimeoutError("read timed out")

    transport = _transport({"api.openalex.org": timeout})
    response = es.search_external(
        "retrieval augmented generation", sources=("openalex",), transport=transport, retries=1)
    assert len(calls) == 2
    assert sleeps == [0.5]
    assert response["ok"] is False
    assert response["errors"]["openalex"]["code"] == "timeout"
    assert response["errors"]["openalex"]["attempts"] == 2
    assert response["provider_receipts"][0]["status"] == "unavailable"


def test_timeout_is_passed_to_transport():
    calls: list[dict] = []
    transport = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)}, calls)
    es.search_external(
        "retrieval augmented generation", sources=("openalex",), transport=transport,
        timeout=7.5, retries=0, reference_year=2026,
    )
    assert calls[0]["timeout"] == 7.5


def test_one_source_failing_does_not_kill_the_others(monkeypatch):
    monkeypatch.setitem(es.SOURCE_MIN_INTERVALS, "crossref", 0.0)
    transport = _transport({
        "api.crossref.org": _http("boom", status=503),
        "api.openalex.org": _http(OPENALEX_PAYLOAD),
    })
    response = es.search_external(
        "retrieval augmented generation", sources=("crossref", "openalex"),
        transport=transport, retries=0, reference_year=2026,
    )
    assert response["ok"] is True
    assert response["degraded"] is True
    assert response["errors"]["crossref"]["code"] == "http_error"
    assert response["errors"]["crossref"]["status"] == 503
    assert "openalex" not in response["errors"]
    receipts = {row["provider"]: row for row in response["provider_receipts"]}
    assert receipts["crossref"]["status"] == "error"
    assert receipts["openalex"]["status"] == "ready"


def test_invalid_json_is_reported_without_retry(monkeypatch):
    monkeypatch.setitem(es.SOURCE_MIN_INTERVALS, "crossref", 0.0)
    calls: list[dict] = []
    transport = _transport({"api.crossref.org": _http("not-json")}, calls)
    response = es.search_external(
        "retrieval augmented generation", sources=("crossref",), transport=transport,
        retries=2, reference_year=2026,
    )
    assert len(calls) == 1
    assert response["errors"]["crossref"]["code"] == "invalid_response"
    assert response["errors"]["crossref"]["attempts"] == 1


def test_unknown_source_and_empty_queries_are_honest():
    def never(url, headers, timeout, body=None):
        raise AssertionError("no network expected")

    empty = es.search_external("   ", transport=never)
    assert empty["ok"] is False
    assert empty["errors"]["_query"]["code"] == "empty_query"
    no_sources = es.search_external("retrieval", sources=(), transport=never)
    assert no_sources["ok"] is False
    assert no_sources["errors"]["_sources"]["code"] == "no_sources"
    unknown = es.search_external("retrieval", sources=("nope",), transport=never)
    assert unknown["ok"] is False
    assert unknown["errors"]["nope"]["code"] == "unknown_source"


# ---------------------------------------------------------------------------
# Keys / politeness headers
# ---------------------------------------------------------------------------


def test_optional_keys_and_contact_headers_are_used_without_leaking(monkeypatch):
    monkeypatch.setenv("S2_API_KEY", "s2-secret-key")
    monkeypatch.setenv("PARTNER_RESEARCH_EMAIL", "researcher@example.org")
    calls: list[dict] = []
    transport = _transport(
        {
            "api.crossref.org": _http(CROSSREF_PAYLOAD),
            "api.openalex.org": _http(OPENALEX_PAYLOAD),
            "api.semanticscholar.org": _http(S2_PAYLOAD),
        },
        calls,
    )
    response = es.search_external(
        "retrieval augmented generation",
        sources=("crossref", "openalex", "semantic_scholar"),
        transport=transport, retries=0, reference_year=2026,
    )
    for call in calls:
        assert "researcher@example.org" in call["headers"]["User-Agent"]
        assert "zty522/partner" in call["headers"]["User-Agent"]
    by_host = {urllib.parse.urlparse(call["url"]).netloc: call for call in calls}
    s2 = by_host["api.semanticscholar.org"]
    assert s2["headers"]["x-api-key"] == "s2-secret-key"
    assert "Authorization" not in s2["headers"]
    for host in ("api.crossref.org", "api.openalex.org"):
        params = urllib.parse.parse_qs(urllib.parse.urlparse(by_host[host]["url"]).query)
        assert params["mailto"] == ["researcher@example.org"]
    assert "s2-secret-key" not in json.dumps(response)


def test_no_keys_required_and_no_auth_headers_sent():
    calls: list[dict] = []
    transport = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)}, calls)
    response = es.search_external(
        "retrieval augmented generation", sources=("openalex",), transport=transport,
        retries=0, reference_year=2026,
    )
    assert response["ok"] is True
    headers = calls[0]["headers"]
    assert "x-api-key" not in headers and "Authorization" not in headers
    params = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]["url"]).query)
    assert "mailto" not in params


# ---------------------------------------------------------------------------
# Cache / offline
# ---------------------------------------------------------------------------


def test_cache_hit_and_disk_persistence(tmp_path):
    calls: list[dict] = []
    transport = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)}, calls)
    first = es.search_external(
        "retrieval augmented generation", sources=("openalex",), workspace=str(tmp_path),
        transport=transport, retries=0, reference_year=2026,
    )
    assert first["cache"]["hit"] is False and len(calls) == 1
    cache_file = tmp_path / "state" / "knowledge" / "external_search_cache.json"
    assert cache_file.is_file()
    assert first["cache"]["path"] == str(cache_file)

    second = es.search_external(
        "retrieval augmented generation", sources=("openalex",), workspace=str(tmp_path),
        transport=transport, retries=0, reference_year=2026,
    )
    assert second["cache"]["hit"] is True
    assert second["cache"]["stale"] is False
    assert len(calls) == 1
    assert [row["id"] for row in second["results"]] == [row["id"] for row in first["results"]]
    assert all(row["status"] == "cached" for row in second["provider_receipts"])

    es.reset_cache()
    third = es.search_external(
        "retrieval augmented generation", sources=("openalex",), workspace=str(tmp_path),
        transport=transport, retries=0, reference_year=2026,
    )
    assert third["cache"]["hit"] is True
    assert len(calls) == 1
    assert [row["title"] for row in third["results"]] == [row["title"] for row in first["results"]]


def test_cache_ttl_expiry_and_offline_stale_fallback(tmp_path, monkeypatch):
    base = 1_700_000_000.0
    monkeypatch.setattr(es, "_wall_clock", lambda: base)
    calls: list[dict] = []
    transport = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)}, calls)
    kwargs = dict(sources=("openalex",), workspace=str(tmp_path), transport=transport,
                  retries=0, reference_year=2026)
    first = es.search_external("retrieval augmented generation", **kwargs)
    assert first["ok"] is True and len(calls) == 1

    monkeypatch.setattr(es, "_wall_clock", lambda: base + 90_000)
    es.reset_cache()
    offline = es.search_external("retrieval augmented generation", allow_network=False, **kwargs)
    assert offline["offline"] is True
    assert offline["fallback"] == "stale_cache"
    assert offline["cache"]["hit"] is True and offline["cache"]["stale"] is True
    assert offline["results"]
    assert len(calls) == 1  # no network in offline mode

    online = es.search_external("retrieval augmented generation", **kwargs)
    assert online["cache"]["hit"] is False
    assert len(calls) == 2  # expired -> refetched
    assert online["ok"] is True


def test_network_failure_uses_stale_cache_when_available(tmp_path, monkeypatch):
    base = 1_700_000_000.0
    monkeypatch.setattr(es, "_wall_clock", lambda: base)
    calls: list[dict] = []
    working = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)}, calls)
    kwargs = dict(sources=("openalex",), workspace=str(tmp_path), retries=0, reference_year=2026)
    es.search_external("retrieval augmented generation", transport=working, **kwargs)
    assert len(calls) == 1

    monkeypatch.setattr(es, "_wall_clock", lambda: base + 90_000)
    es.reset_cache()
    failing = _transport({"api.openalex.org": _http("down", status=503)})
    response = es.search_external("retrieval augmented generation", transport=failing, **kwargs)
    assert response["fallback"] == "stale_cache"
    assert response["offline"] is False
    assert response["degraded"] is True
    assert response["cache"]["hit"] is True and response["cache"]["stale"] is True
    assert response["results"]
    assert response["errors"]["openalex"]["code"] == "http_error"


def test_offline_without_cache_returns_honest_empty():
    def never(url, headers, timeout, body=None):
        raise AssertionError("no network expected")

    response = es.search_external(
        "retrieval augmented generation", sources=("arxiv", "openalex"),
        allow_network=False, transport=never,
    )
    assert response["ok"] is False
    assert response["results"] == []
    assert response["offline"] is True
    assert response["degraded"] is True
    assert response["cache"]["hit"] is False
    assert response["errors"]["arxiv"]["code"] == "offline_no_cache"
    assert response["errors"]["openalex"]["code"] == "offline_no_cache"
    assert all(row["status"] == "unavailable" for row in response["provider_receipts"])


def test_cache_is_bounded_by_entries(tmp_path):
    calls: list[dict] = []
    transport = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)}, calls)
    for index in range(3):
        es.search_external(
            f"query {index} memory", sources=("openalex",), workspace=str(tmp_path),
            transport=transport, retries=0, cache_max_entries=2, reference_year=2026,
        )
    cache_file = tmp_path / "state" / "knowledge" / "external_search_cache.json"
    data = json.loads(cache_file.read_text(encoding="utf-8"))
    assert len(data["entries"]) <= 2
    assert len(es._PROCESS_CACHE) <= 2


# ---------------------------------------------------------------------------
# Optional web adapter
# ---------------------------------------------------------------------------


WEB_PAYLOAD = {
    "results": [{
        "title": "Web Result on Retrieval",
        "url": "https://example.org/w",
        "snippet": "retrieval augmented generation notes",
        "published": "2024-03-01",
        "authors": ["N. Author"],
    }]
}


def test_web_adapter_is_off_by_default_and_not_requested_implicitly(monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_SEARCH_URL", "https://web.example/api")
    assert "web" not in es.DEFAULT_SOURCES
    calls: list[dict] = []
    transport = _transport({
        "api.openalex.org": _http(OPENALEX_PAYLOAD),
        "web.example": _http(WEB_PAYLOAD),
    }, calls)
    response = es.search_external(
        "retrieval augmented generation", sources=("openalex",),
        transport=transport, retries=0, reference_year=2026,
    )
    assert response["ok"] is True
    assert all("web.example" not in call["url"] for call in calls)
    assert "web" not in response["sources"]


def test_web_adapter_without_configuration_degrades_cleanly(monkeypatch):
    monkeypatch.delenv("PARTNER_WEB_SEARCH_URL", raising=False)

    def never(url, headers, timeout, body=None):
        raise AssertionError("no network expected")

    response = es.search_external(
        "retrieval augmented generation", sources=("web",), transport=never,
        retries=0, reference_year=2026,
    )
    assert response["ok"] is False
    assert response["errors"]["web"]["code"] == "web_not_configured"
    assert response["provider_receipts"][0]["status"] == "unconfigured"


def test_web_adapter_uses_configured_endpoint_and_key(monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_SEARCH_URL", "https://web.example/api")
    monkeypatch.setenv("PARTNER_WEB_SEARCH_KEY", "web-secret")
    calls: list[dict] = []
    transport = _transport({"web.example": _http(WEB_PAYLOAD)}, calls)
    response = es.search_external(
        "retrieval augmented generation", sources=("web",), transport=transport,
        retries=0, reference_year=2026,
    )
    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == "https://web.example/api"
    assert call["headers"]["Authorization"] == "Bearer web-secret"
    assert json.loads(call["body"].decode("utf-8")) == {
        "query": "retrieval augmented generation", "limit": 10}
    assert response["ok"] is True
    assert response["errors"] == {}
    record = response["results"][0]
    assert record["source"] == "web"
    assert record["type"] == "webpage"
    assert record["year"] == 2024
    assert "web-secret" not in json.dumps(response)


# ---------------------------------------------------------------------------
# Citation formatting
# ---------------------------------------------------------------------------


def _sample_record():
    return {
        "title": "Retrieval Augmented Generation",
        "authors": ["Jane Doe", "John Smith"],
        "year": 2024,
        "venue": "Journal of Agents",
        "doi": "10.1000/rag",
        "url": "https://example.org/rag",
    }


def test_format_citation_apa_mla_plain_and_fallback():
    record = _sample_record()
    assert es.format_citation(record, style="apa") == (
        "Doe, J., & Smith, J. (2024). Retrieval Augmented Generation. "
        "Journal of Agents. https://example.org/rag")
    mla = es.format_citation(record, style="mla")
    assert 'Doe, Jane, and Smith, John "Retrieval Augmented Generation."' in mla
    assert 'Generation." Journal of Agents' in mla
    assert '.".' not in mla
    assert "Journal of Agents, 2024." in mla
    assert mla.endswith("https://example.org/rag")
    assert es.format_citation(record, style="plain") == (
        "Jane Doe, John Smith (2024). Retrieval Augmented Generation. "
        "Journal of Agents. https://example.org/rag")
    assert es.format_citation(record, style="unknown") == es.format_citation(record, style="apa")


def test_format_citation_degrades_gracefully_for_missing_fields():
    record = {"title": "Untitled Work", "authors": [], "year": None, "venue": "",
              "url": "https://example.org/x"}
    assert es.format_citation(record) == "Anonymous (n.d.). Untitled Work. https://example.org/x"
    cjk = {"title": "智能体综述", "authors": ["张三"], "year": 2024, "venue": "计算机学报",
           "url": "https://example.org/cn"}
    assert es.format_citation(cjk, style="plain").startswith("张三 (2024). 智能体综述.")


def test_format_results_numbering_empty_and_abstract():
    record = _sample_record()
    payload = {"results": [record, {"title": "Second", "authors": ["A B"], "year": 2020,
                                    "url": "https://example.org/2"}]}
    text = es.format_results(payload, style="plain", max_items=1)
    assert text.startswith("1. ")
    assert "2." not in text
    assert es.format_results({"results": []}) == ""
    assert es.format_results([record]) == "1. " + es.format_citation(record)
    with_abstract = es.format_results([{**record, "abstract": "An abstract"}], include_abstract=True)
    assert "An abstract" in with_abstract


# ---------------------------------------------------------------------------
# Public seams
# ---------------------------------------------------------------------------


class _FakeRecorder:
    created: list["_FakeRecorder"] = []

    def __init__(self, workspace):
        self.workspace = workspace
        self.calls: list[dict] = []
        type(self).created.append(self)

    def add_knowledge(self, **kwargs):
        self.calls.append(kwargs)


def test_search_and_record_uses_existing_recorder(tmp_path, monkeypatch):
    import partner.dialogue.recorder as recorder_module

    _FakeRecorder.created = []
    monkeypatch.setattr(recorder_module, "Recorder", _FakeRecorder)
    transport = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)})
    response = es.search_and_record(
        "retrieval augmented generation", workspace=str(tmp_path), sources=("openalex",),
        transport=transport, retries=0, reference_year=2026,
    )
    assert response["ok"] is True
    assert len(_FakeRecorder.created) == 1
    recorder = _FakeRecorder.created[0]
    assert recorder.workspace == str(tmp_path)
    assert recorder.calls
    assert all(call["entry_type"] == "search_result" for call in recorder.calls)
    assert all(call["source"] == "external_search" for call in recorder.calls)
    assert all(call["confidence"] == 0.7 for call in recorder.calls)


def test_searcher_search_external_wrapper_routes_to_adapters(monkeypatch):
    from partner.knowledge import searcher

    captured: dict = {}

    def fake_search_external(topic, *, sources=None, limit=10, workspace="", **kwargs):
        captured.update(topic=topic, sources=sources, limit=limit, workspace=workspace, kwargs=kwargs)
        return {"ok": True, "results": []}

    monkeypatch.setattr("partner.knowledge.external_search.search_external", fake_search_external)
    result = searcher.search_external("agent memory", limit=3, workspace="/tmp/ws")
    assert result == {"ok": True, "results": []}
    assert captured["topic"] == "agent memory"
    assert captured["sources"] == ("arxiv", "crossref", "openalex", "semantic_scholar")
    assert captured["limit"] == 3
    assert captured["workspace"] == "/tmp/ws"


# ---------------------------------------------------------------------------
# Review follow-ups (2026-12-22): env limits, bounded retries, credentials,
# per-source contacts, cache replay and MLA punctuation
# ---------------------------------------------------------------------------


def test_env_limit_is_used_when_limit_is_not_passed(monkeypatch):
    monkeypatch.setenv("PARTNER_EXTERNAL_SEARCH_LIMIT", "3")
    calls: list[dict] = []
    transport = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)}, calls)
    es.search_external(
        "retrieval augmented generation", sources=("openalex",),
        transport=transport, retries=0, reference_year=2026,
    )
    params = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]["url"]).query)
    assert params["per-page"] == ["3"]

    # An explicit limit wins over the environment default.
    es.reset_cache()
    calls.clear()
    es.search_external(
        "retrieval augmented generation", sources=("openalex",), limit=2,
        transport=transport, retries=0, reference_year=2026,
    )
    params = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]["url"]).query)
    assert params["per-page"] == ["2"]


def test_searcher_wrapper_honours_env_limit(monkeypatch):
    from partner.knowledge import searcher

    monkeypatch.setenv("PARTNER_EXTERNAL_SEARCH_LIMIT", "2")
    calls: list[dict] = []
    transport = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)}, calls)
    response = searcher.search_external(
        "retrieval augmented generation", sources=("openalex",),
        transport=transport, retries=0, reference_year=2026,
    )
    assert response["ok"] is True
    params = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]["url"]).query)
    assert params["per-page"] == ["2"]


def test_429_retry_after_http_date_is_honoured(monkeypatch):
    monkeypatch.setitem(es.SOURCE_MIN_INTERVALS, "crossref", 0.0)
    sleeps: list[float] = []
    monkeypatch.setattr(es, "_sleep", lambda seconds: sleeps.append(seconds))
    transport = _transport(
        {"api.crossref.org": _sequence(
            _http("", status=429,
                  headers={"Retry-After": "Tue, 14 Nov 2023 22:13:30 GMT"}),
            _http(CROSSREF_PAYLOAD),
        )}
    )
    response = es.search_external(
        "retrieval augmented generation", sources=("crossref",),
        transport=transport, retries=1, reference_year=2026,
    )
    assert response["ok"] is True
    assert sleeps == [10.0]


def test_5xx_is_retried_then_succeeds(monkeypatch):
    monkeypatch.setitem(es.SOURCE_MIN_INTERVALS, "crossref", 0.0)
    sleeps: list[float] = []
    monkeypatch.setattr(es, "_sleep", lambda seconds: sleeps.append(seconds))
    calls: list[dict] = []
    transport = _transport(
        {"api.crossref.org": _sequence(
            _http("", status=503), _http(CROSSREF_PAYLOAD))},
        calls,
    )
    response = es.search_external(
        "retrieval augmented generation", sources=("crossref",),
        transport=transport, retries=1, reference_year=2026,
    )
    assert len(calls) == 2
    assert sleeps == [0.5]
    assert response["ok"] is True
    assert response["provider_receipts"][0]["attempts"] == 2


def test_non_retryable_transport_error_is_not_retried(monkeypatch):
    monkeypatch.setitem(es.SOURCE_MIN_INTERVALS, "openalex", 0.0)
    calls: list[str] = []

    def boom(url, headers, timeout, body=None):
        calls.append(url)
        raise RuntimeError("boom")

    transport = _transport({"api.openalex.org": boom})
    response = es.search_external(
        "retrieval augmented generation", sources=("openalex",),
        transport=transport, retries=2,
    )
    assert len(calls) == 1
    error = response["errors"]["openalex"]
    assert error["code"] == "transport_error"
    assert error["attempts"] == 1
    assert error["retryable"] is False


def test_rejected_optional_semantic_scholar_key_falls_back_to_keyless(monkeypatch):
    monkeypatch.setenv("S2_API_KEY", "bad-key-value")
    calls: list[dict] = []

    def handler(url, headers, timeout, body=None):
        calls.append(dict(headers))
        if headers.get("x-api-key"):
            return _http('{"error": "unauthorized"}', status=401)
        return _http(S2_PAYLOAD)

    transport = _transport({"api.semanticscholar.org": handler})
    response = es.search_external(
        "retrieval augmented generation", sources=("semantic_scholar",),
        transport=transport, retries=0, reference_year=2026,
    )
    assert len(calls) == 2
    assert calls[0]["x-api-key"] == "bad-key-value"
    assert "x-api-key" not in calls[1]
    assert response["ok"] is True
    assert response["errors"] == {}
    assert response["provider_receipts"][0]["status"] == "ready"
    assert response["provider_receipts"][0]["attempts"] == 2
    assert "bad-key-value" not in json.dumps(response)


def test_provider_specific_polite_contacts_do_not_leak(monkeypatch):
    monkeypatch.setenv("CROSSREF_MAILTO", "crossref@example.org")
    monkeypatch.setenv("OPENALEX_MAILTO", "openalex@example.org")
    calls: list[dict] = []
    transport = _transport(
        {
            "api.crossref.org": _http(CROSSREF_PAYLOAD),
            "api.openalex.org": _http(OPENALEX_PAYLOAD),
        },
        calls,
    )
    es.search_external(
        "retrieval augmented generation", sources=("crossref", "openalex"),
        transport=transport, retries=0, reference_year=2026,
    )
    by_host = {urllib.parse.urlparse(call["url"]).netloc: call for call in calls}
    crossref_params = urllib.parse.parse_qs(
        urllib.parse.urlparse(by_host["api.crossref.org"]["url"]).query)
    openalex_params = urllib.parse.parse_qs(
        urllib.parse.urlparse(by_host["api.openalex.org"]["url"]).query)
    assert crossref_params["mailto"] == ["crossref@example.org"]
    assert openalex_params["mailto"] == ["openalex@example.org"]
    for call in calls:
        assert "crossref@example.org" not in call["headers"]["User-Agent"]
        assert "openalex@example.org" not in call["headers"]["User-Agent"]


def test_title_dedupe_fills_doi_and_rewrites_id():
    openalex = {
        "results": [{
            "id": "https://openalex.org/W7",
            "title": "Deep Learning for Cardiac Mechanics",
            "publication_year": 2024,
            "authorships": [{"author": {"display_name": "Ada Lovelace"}}],
            "primary_location": {"landing_page_url": "https://example.org/cardiac"},
            "cited_by_count": 0,
            "type": "article",
        }]
    }
    crossref = {
        "message": {"items": [{
            "DOI": "10.1234/cardiac", "title": ["Deep Learning for Cardiac Mechanics"],
            "author": [{"given": "Ada", "family": "Lovelace"}],
            "issued": {"date-parts": [[2024]]},
            "URL": "https://doi.org/10.1234/cardiac",
            "container-title": ["Journal of Cardiac Mechanics"],
            "type": "journal-article",
        }]}}
    transport = _transport({
        "api.openalex.org": _http(openalex),
        "api.crossref.org": _http(crossref),
    })
    response = es.search_external(
        "cardiac mechanics", sources=("openalex", "crossref"),
        transport=transport, retries=0, reference_year=2026,
    )
    assert response["count"] == 1
    record = response["results"][0]
    assert record["source"] == "openalex"
    assert record["doi"] == "10.1234/cardiac"
    assert record["id"] == "doi:10.1234/cardiac"
    assert "crossref" in record["also_in"]


def test_offline_uses_fresh_cache_without_network(tmp_path):
    calls: list[dict] = []
    transport = _transport({"api.openalex.org": _http(OPENALEX_PAYLOAD)}, calls)
    kwargs = dict(sources=("openalex",), workspace=str(tmp_path), transport=transport,
                  retries=0, reference_year=2026)
    es.search_external("retrieval augmented generation", **kwargs)
    assert len(calls) == 1
    offline = es.search_external("retrieval augmented generation", allow_network=False, **kwargs)
    assert offline["offline"] is True
    assert offline["cache"]["hit"] is True and offline["cache"]["stale"] is False
    assert offline["fallback"] == ""
    assert offline["errors"] == {}
    assert len(calls) == 1


def test_cached_partial_result_replays_degraded(tmp_path):
    calls: list[dict] = []
    transport = _transport(
        {
            "api.crossref.org": _http("boom", status=503),
            "api.openalex.org": _http(OPENALEX_PAYLOAD),
        },
        calls,
    )
    kwargs = dict(sources=("crossref", "openalex"), workspace=str(tmp_path),
                  transport=transport, retries=0, reference_year=2026)
    first = es.search_external("retrieval augmented generation", **kwargs)
    assert first["ok"] is True and first["degraded"] is True
    assert "crossref" in first["errors"]
    assert len(calls) == 2

    second = es.search_external("retrieval augmented generation", **kwargs)
    assert second["cache"]["hit"] is True and second["cache"]["stale"] is False
    assert second["degraded"] is True
    assert second["errors"] == {}
    assert all(row["status"] == "cached" for row in second["provider_receipts"])
    assert len(calls) == 2


@pytest.mark.skipif(
    not os.environ.get("PARTNER_EXTERNAL_SEARCH_LIVE"),
    reason="opt-in live network test; set PARTNER_EXTERNAL_SEARCH_LIVE=1",
)
def test_live_keyless_scholarly_sources_opt_in():
    """One opt-in live probe of the four keyless scholarly adapters.

    CI skips this unless PARTNER_EXTERNAL_SEARCH_LIVE is set.  It asserts the
    per-source receipt vocabulary rather than results: Semantic Scholar (and
    sometimes arXiv) legitimately return 429 from the shared keyless pools.
    """
    response = es.search_external(
        "recursive self-improvement coding agents",
        sources=("arxiv", "crossref", "openalex", "semantic_scholar"),
        limit=3,
        timeout=20,
        retries=1,
        reference_year=2026,
    )
    receipts = {row["provider"]: row for row in response["provider_receipts"]}
    assert set(receipts) == {"arxiv", "crossref", "openalex", "semantic_scholar"}
    for receipt in receipts.values():
        assert receipt["status"] in {"ready", "empty", "throttled", "unavailable", "error"}
        assert "error" in receipt
    if not response["ok"]:
        pytest.skip("live scholarly sources unavailable: "
                    + ",".join(sorted(response["errors"])))
