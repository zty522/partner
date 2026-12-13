"""Provider seam for research retrieval (arXiv / OpenAlex / Crossref / future).

The retrieval Event currently owns provider-specific code; this module defines
the stable vocabulary a provider must expose so a new source can be added
without leaking its quirks into the Event: a name, readiness, one search call,
and a structured error/status receipt.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str = ""
    snippet: str = ""
    published: str = ""
    provider: str = ""


@dataclass
class ProviderReceipt:
    provider: str
    status: str = "unknown"  # ready | empty | throttled | unavailable | error
    rows: int = 0
    kept: int = 0
    error: str = ""
    seconds: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider, "status": self.status,
            "rows": self.rows, "kept": self.kept,
            "error": self.error, "seconds": round(self.seconds, 2),
        }


class SearchProvider(Protocol):
    name: str

    def ready(self) -> bool: ...
    def search(self, query: str, limit: int = 10) -> List[SearchHit]: ...


_PROVIDERS: Dict[str, SearchProvider] = {}


def register(provider: SearchProvider) -> None:
    _PROVIDERS[str(provider.name)] = provider


def providers() -> List[SearchProvider]:
    return list(_PROVIDERS.values())


def choose(*, preferred: str = "", ready_only: bool = True) -> Optional[SearchProvider]:
    if preferred and preferred in _PROVIDERS:
        candidate = _PROVIDERS[preferred]
        return candidate if (not ready_only or candidate.ready()) else None
    for provider in _PROVIDERS.values():
        if not ready_only or provider.ready():
            return provider
    return None


def receipt_from_stats(provider: str, stats: Dict[str, Any]) -> ProviderReceipt:
    """Map the Event's legacy per-provider counters into a uniform receipt."""

    prefix = provider.lower()
    queries = int(stats.get(f"{prefix}_queries") or 0)
    rows = int(stats.get(f"{prefix}_rows") or 0)
    kept = int(stats.get(f"{prefix}_kept") or 0)
    errors = stats.get(f"{prefix}_errors") or []
    if errors:
        status = "error"
    elif queries and rows == 0:
        status = "empty"
    elif kept:
        status = "ready"
    else:
        status = "empty"
    return ProviderReceipt(provider=provider, status=status, rows=rows, kept=kept,
                           error=str(errors[0] if errors else "")[:240],
                           seconds=float(stats.get(f"{prefix}_seconds") or 0.0))


__all__ = ["ProviderReceipt", "SearchHit", "SearchProvider", "choose", "providers",
           "receipt_from_stats", "register"]
