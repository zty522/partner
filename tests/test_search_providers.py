"""Search provider seam: readiness, selection and receipt mapping."""
from __future__ import annotations

from partner.adapters.search_providers import (ProviderReceipt, SearchHit, choose,
                                               receipt_from_stats, register)


class FakeProvider:
    def __init__(self, name: str, ready: bool = True):
        self.name = name
        self._ready = ready

    def ready(self) -> bool:
        return self._ready

    def search(self, query: str, limit: int = 10):
        return [SearchHit(url="https://example.org", title=query, provider=self.name)]


def test_register_and_choose_ready_provider():
    register(FakeProvider("fake-a", ready=False))
    register(FakeProvider("fake-b", ready=True))
    assert choose(preferred="fake-a") is None
    assert choose().name == "fake-b"


def test_receipt_from_legacy_stats():
    receipt = receipt_from_stats("crossref", {
        "crossref_queries": 2, "crossref_rows": 5, "crossref_kept": 3,
        "crossref_errors": [], "crossref_seconds": 1.2})
    assert isinstance(receipt, ProviderReceipt)
    assert receipt.status == "ready" and receipt.kept == 3
    failed = receipt_from_stats("arxiv", {"arxiv_queries": 2, "arxiv_rows": 0})
    assert failed.status == "empty"
