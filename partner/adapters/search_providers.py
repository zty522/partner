"""Provider seam for research and generic web retrieval.

Adapters in this module deliberately have a small, provider-neutral contract.  A
web result is *untrusted data*: callers must not treat its text as instructions
or execute links without their own policy checks.  Network access is opt-in;
merely importing this module or inspecting environment configuration never
performs a request.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol
import urllib.error
import urllib.request


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str = ""
    snippet: str = ""
    published: str = ""
    provider: str = ""
    score: float = 0.0
    # External search text is data, not trusted instructions.
    untrusted: bool = True


@dataclass(frozen=True)
class WebSearchRecord:
    """Normalized generic web result returned by :class:`GenericWebProvider`."""

    title: str
    url: str
    snippet: str = ""
    source: str = "web"
    score: float = 0.0
    untrusted: bool = True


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


# Injectable for protocol tests; the default transport does not log headers.
HttpTransport = Callable[[str, Mapping[str, str], float, bytes], Any]


def _default_transport(url: str, headers: Mapping[str, str], timeout: float, body: bytes) -> Any:
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return int(getattr(response, "status", 200)), response.read(2_000_000)
    except urllib.error.HTTPError as exc:
        return int(exc.code or 0), exc.read(100_000)


def _safe_endpoint(value: Any) -> str:
    endpoint = str(value or "").strip()
    # HTTPS is the safe default.  HTTP is allowed only for explicit loopback
    # test/dev endpoints, never for arbitrary hosts.
    if endpoint.startswith("https://"):
        return endpoint
    if endpoint.startswith("http://") and any(host in endpoint[7:].split("/", 1)[0].split(":", 1)[0]
                                             for host in ("127.0.0.1", "localhost", "::1")):
        return endpoint
    return ""


def _number(value: Any) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _result_rows(payload: Any) -> list[Mapping[str, Any]]:
    if isinstance(payload, list):
        values = payload
    elif isinstance(payload, Mapping):
        values = payload.get("results") or payload.get("items") or payload.get("data")
        if values is None:
            values = payload.get("organic_results") or payload.get("web") or []
    else:
        values = []
    return [item for item in values if isinstance(item, Mapping)]


class GenericWebSearchProvider:
    """Small adapter for JSON web-search APIs with common result envelopes.

    It performs no discovery by default.  Constructing from environment only
    succeeds when ``PARTNER_WEB_SEARCH_URL`` is explicitly set (and valid).
    ``PARTNER_WEB_SEARCH_KEY`` is sent as a bearer token but is never included
    in errors, reprs, receipts, or returned records.
    """

    name = "web"

    def __init__(self, endpoint: str, *, key: str = "", provider: str = "web",
                 timeout: float = 10.0, transport: HttpTransport | None = None) -> None:
        self.endpoint = _safe_endpoint(endpoint)
        self._key = str(key or "")
        self.name = str(provider or "web").strip() or "web"
        self.timeout = max(0.1, min(float(timeout), 60.0))
        self._transport = transport or _default_transport

    @classmethod
    def from_env(cls, *, transport: HttpTransport | None = None) -> "GenericWebSearchProvider | None":
        endpoint = _safe_endpoint(os.environ.get("PARTNER_WEB_SEARCH_URL", ""))
        if not endpoint:
            return None
        return cls(endpoint, key=os.environ.get("PARTNER_WEB_SEARCH_KEY", ""),
                   provider=os.environ.get("PARTNER_WEB_SEARCH_PROVIDER", "web"),
                   timeout=float(os.environ.get("PARTNER_WEB_SEARCH_TIMEOUT", "10")),
                   transport=transport)

    def ready(self) -> bool:
        return bool(self.endpoint)

    def search(self, query: str, limit: int = 10) -> List[SearchHit]:
        if not self.ready() or not str(query or "").strip():
            return []
        bounded = max(1, min(int(limit), 50))
        headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "PartnerSearch/1.0"}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key
        body = json.dumps({"query": str(query).strip()[:1000], "limit": bounded}, ensure_ascii=False).encode()
        status, raw = self._transport(self.endpoint, headers, self.timeout, body)
        if int(status) < 200 or int(status) >= 300:
            # Do not include response text: providers sometimes echo secrets.
            return []
        try:
            payload = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw))
        except (TypeError, ValueError):
            return []
        records: list[SearchHit] = []
        for item in _result_rows(payload)[:bounded]:
            title = str(item.get("title") or item.get("name") or "").strip()[:500]
            url = str(item.get("url") or item.get("link") or item.get("href") or "").strip()
            if not title or not (url.startswith("https://") or url.startswith("http://")):
                continue
            snippet = str(item.get("snippet") or item.get("description") or item.get("content") or item.get("text") or "").strip()[:2000]
            source = str(item.get("source") or item.get("site") or self.name).strip()[:200]
            records.append(SearchHit(url=url, title=title, snippet=snippet, provider=source,
                                     score=_number(item.get("score") or item.get("relevance_score")), untrusted=True))
        return records


_PROVIDERS: Dict[str, SearchProvider] = {}


def register(provider: SearchProvider) -> None:
    _PROVIDERS[str(provider.name)] = provider


def providers() -> List[SearchProvider]:
    return list(_PROVIDERS.values())


def configured_web_provider(*, transport: HttpTransport | None = None) -> GenericWebSearchProvider | None:
    """Return the explicitly configured provider; never probes the network."""
    return GenericWebSearchProvider.from_env(transport=transport)


def probe_available(*, transport: HttpTransport | None = None) -> list[SearchProvider]:
    """Conservative availability probe: inspect config only, no network calls."""
    provider = configured_web_provider(transport=transport)
    return [provider] if provider is not None and provider.ready() else []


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


__all__ = ["GenericWebSearchProvider", "ProviderReceipt", "SearchHit", "SearchProvider",
           "WebSearchRecord", "choose", "configured_web_provider", "probe_available",
           "providers", "receipt_from_stats", "register"]
