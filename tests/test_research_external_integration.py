"""Integration tests: source_retrieve's final literature fallback rung.

The existing arXiv -> OpenAlex -> Crossref chain is preserved.  Only when
Crossref itself yields zero rows does the paper fallback call the new
multi-source client (Semantic Scholar).  Everything here is offline: HTTP and
the client seam are stubbed, so these tests are fast and deterministic.
"""
from __future__ import annotations

import json
import urllib.request
from types import SimpleNamespace

import partner.runtime.source_evidence as evidence
from partner.events.research import active_learning as module

REQUEST = "调研 2026 年 RSI 在 coding agent 上的代表性论文与风险控制做法，给出 3 条要点"


def _ctx(tmp_path) -> SimpleNamespace:
    return SimpleNamespace(
        adapter=object(),
        workspace=str(tmp_path / "ws"),
        working_dir=str(tmp_path / "work"),
        job_id="job_external",
        request="",
    )


def _params() -> dict:
    return {
        "request": REQUEST,
        "queries": ["recursive self-improvement coding agent"],
        "flow_id": "flow_test",
    }


def _fake_fetch(url, directory):
    directory.mkdir(parents=True, exist_ok=True)
    text = f"# {url}\n" + ("evidence " * 80)
    raw = directory / "source.bin"
    txt = directory / "source.txt"
    raw.write_bytes(text.encode("utf-8"))
    txt.write_text(text, encoding="utf-8")
    return {
        "url": url, "final_url": url, "content_type": "text/html",
        "bytes": len(text.encode("utf-8")), "raw_path": str(raw),
        "text_path": str(txt), "sha256": "x", "text_sha256": "y",
        "text_chars": len(text),
    }


def _block_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise OSError("network disabled in unit test")

    monkeypatch.setattr(urllib.request, "urlopen", blocked)


def _empty_legacy_providers(monkeypatch):
    monkeypatch.setattr(module, "_arxiv_search", lambda *args, **kwargs: [])
    monkeypatch.setattr(module, "_openalex_search", lambda *args, **kwargs: [])
    monkeypatch.setattr(module, "_openalex_fallback_rows", lambda *args, **kwargs: ([], {}))


FAKE_EXTERNAL_RESULTS = [
    {
        "title": "Recursive self-improvement for coding agents",
        "url": "https://doi.org/10.1234/ext-1",
        "abstract": "self-improving coding agents with risk controls",
        "year": 2026, "source": "semantic_scholar", "doi": "10.1234/ext-1",
    },
    {
        "title": "Risk controls for self-improving agents",
        "url": "https://doi.org/10.1234/ext-2",
        "abstract": "safety and risk guardrails for coding agents",
        "year": 2025, "source": "semantic_scholar", "doi": "10.1234/ext-2",
    },
]


def test_source_retrieve_uses_external_client_when_legacy_providers_are_empty(tmp_path, monkeypatch):
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    _empty_legacy_providers(monkeypatch)
    _block_network(monkeypatch)
    monkeypatch.setattr(evidence, "fetch", _fake_fetch)

    external_calls: list[tuple[str, dict]] = []

    def fake_external(query, **kwargs):
        external_calls.append((query, kwargs))
        return {
            "ok": True,
            "results": [dict(row) for row in FAKE_EXTERNAL_RESULTS],
            "errors": {},
            "cache": {"hit": False},
            "provider_receipts": [{"provider": "semantic_scholar", "status": "ready", "rows": 2}],
        }

    monkeypatch.setattr("partner.knowledge.searcher.search_external", fake_external)
    result = module.source_retrieve(_ctx(tmp_path), _params())

    assert result["ok"] is True
    output = result["semantic_output"]
    urls = {row["url"] for row in output["sources"]}
    assert {"https://doi.org/10.1234/ext-1", "https://doi.org/10.1234/ext-2"} <= urls
    assert all(row["source_kind"] == "paper" for row in output["sources"])
    stats = output["arxiv"]
    assert stats["external_search_queries"] >= 1
    assert stats["external_search_rows"] >= 2
    assert stats["external_search_kept"] >= 1
    assert stats["external_search_used"] is True
    # Crossref returned zero rows; its receipt must not be inflated by the
    # Semantic Scholar rows it delegated to.
    assert stats["crossref_kept"] == 0
    receipts = {row["provider"]: row for row in output["provider_receipts"]}
    assert receipts["crossref"]["kept"] == 0
    assert receipts["semantic_scholar"]["status"] == "ready"
    assert receipts["semantic_scholar"]["kept"] >= 1
    assert external_calls
    first_query, first_kwargs = external_calls[0]
    assert first_kwargs["sources"] == ("semantic_scholar",)
    assert first_kwargs["workspace"] == str(tmp_path / "ws")
    assert "Semantic Scholar 外部检索兜底保留" in result["summary"]


def test_source_retrieve_skips_external_client_when_crossref_returns_rows(tmp_path, monkeypatch):
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    _empty_legacy_providers(monkeypatch)
    monkeypatch.setattr(evidence, "fetch", _fake_fetch)
    payload = {"message": {"items": [{
        "DOI": "10.1234/cr",
        "title": ["Recursive self-improvement for coding agents"],
        "published": {"date-parts": [[2026]]},
        "abstract": "self-improving coding agents with risk controls",
        "URL": "https://doi.org/10.1234/cr",
        "type": "journal-article",
    }]}}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(urllib.request, "urlopen", lambda *args, **kwargs: _Response())
    external_calls: list = []

    def fake_external(*args, **kwargs):
        external_calls.append((args, kwargs))
        raise AssertionError("external fallback must not run when Crossref yields rows")

    monkeypatch.setattr("partner.knowledge.searcher.search_external", fake_external)
    result = module.source_retrieve(_ctx(tmp_path), _params())

    assert result["ok"] is True
    output = result["semantic_output"]
    assert any(row["url"] == "https://doi.org/10.1234/cr" for row in output["sources"])
    assert external_calls == []
    assert not output["arxiv"].get("external_search_queries")


def test_external_fallback_errors_are_recorded_not_raised(tmp_path, monkeypatch):
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    _empty_legacy_providers(monkeypatch)
    _block_network(monkeypatch)
    monkeypatch.setattr(evidence, "fetch", _fake_fetch)

    def boom(*args, **kwargs):
        raise RuntimeError("external client exploded")

    monkeypatch.setattr("partner.knowledge.searcher.search_external", boom)
    result = module.source_retrieve(_ctx(tmp_path), _params())

    assert result["ok"] is True
    output = result["semantic_output"]
    assert output["sources"] == []
    stats = output["arxiv"]
    assert stats["external_search_queries"] >= 1
    assert any("RuntimeError" in str(entry)
               for entry in stats.get("external_search_errors") or [])
    receipts = {row["provider"]: row for row in output["provider_receipts"]}
    assert receipts["semantic_scholar"]["status"] == "error"


def test_external_fallback_honours_offline_kill_switch(tmp_path, monkeypatch):
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PARTNER_EXTERNAL_SEARCH_ALLOW_NETWORK", "0")
    _empty_legacy_providers(monkeypatch)
    _block_network(monkeypatch)
    monkeypatch.setattr(evidence, "fetch", _fake_fetch)

    captured: list[dict] = []

    def fake_external(query, **kwargs):
        captured.append(dict(kwargs))
        return {
            "ok": False,
            "results": [],
            "errors": {"semantic_scholar": {"code": "offline_no_cache"}},
            "cache": {"hit": False},
            "provider_receipts": [{"provider": "semantic_scholar", "status": "unavailable"}],
        }

    monkeypatch.setattr("partner.knowledge.searcher.search_external", fake_external)
    result = module.source_retrieve(_ctx(tmp_path), _params())

    assert result["ok"] is True
    assert captured and captured[0]["allow_network"] is False
    output = result["semantic_output"]
    assert output["sources"] == []
    assert any("offline_no_cache" in str(entry)
               for entry in output["arxiv"].get("external_search_errors") or [])


def test_real_external_client_offline_in_event_is_honest(tmp_path, monkeypatch):
    """With network disabled the Event still completes and reports the cache miss."""
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PARTNER_EXTERNAL_SEARCH_ALLOW_NETWORK", "0")
    _empty_legacy_providers(monkeypatch)
    _block_network(monkeypatch)
    monkeypatch.setattr(evidence, "fetch", _fake_fetch)

    result = module.source_retrieve(_ctx(tmp_path), _params())

    assert result["ok"] is True
    output = result["semantic_output"]
    assert output["sources"] == []
    stats = output["arxiv"]
    assert stats["external_search_queries"] >= 1
    assert stats["external_search_rows"] == 0
    assert stats["external_search_kept"] == 0
    assert any("offline_no_cache" in str(entry)
               for entry in stats.get("external_search_errors") or [])
    receipts = {row["provider"]: row for row in output["provider_receipts"]}
    assert receipts["semantic_scholar"]["status"] == "error"


def test_malformed_external_response_shape_is_isolated(tmp_path, monkeypatch):
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    _empty_legacy_providers(monkeypatch)
    _block_network(monkeypatch)
    monkeypatch.setattr(evidence, "fetch", _fake_fetch)

    def malformed(query, **kwargs):
        return {
            "ok": False,
            "results": {"unexpected": "shape"},
            "errors": {"semantic_scholar": {"code": "rate_limited"}},
            "cache": [],
            "provider_receipts": [],
        }

    monkeypatch.setattr("partner.knowledge.searcher.search_external", malformed)
    result = module.source_retrieve(_ctx(tmp_path), _params())

    assert result["ok"] is True
    output = result["semantic_output"]
    assert output["sources"] == []
    stats = output["arxiv"]
    assert stats["external_search_queries"] >= 1
    assert stats["external_search_rows"] == 0
    assert any("rate_limited" in str(entry)
               for entry in stats.get("external_search_errors") or [])
    receipts = {row["provider"]: row for row in output["provider_receipts"]}
    assert receipts["semantic_scholar"]["status"] == "error"
