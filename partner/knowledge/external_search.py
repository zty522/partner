"""Reliable multi-source external literature search for Partner.

This module is the external research client used by the research Event and by
callers that need literature / material retrieval.  It is provider-oriented in
the spirit of DSH's ``ctx.web`` service: one normalized request, one unified
result shape, per-provider receipts/errors, and no provider leaking its wire
format into callers.

Public API
----------
``search_external(query, *, sources=None, limit=None, workspace="", allow_network=True,
timeout=None, user_agent=None, retries=None, cache_ttl=None, year_from=None,
year_to=None, transport=None)`` -> JSON-serializable dict with
``results`` (unified records), ``errors`` (per source), ``degraded``,
``cache``, ``provider_receipts`` and ``query_plan``.

``build_query_plan(query, ...)`` -> deterministic query interpretation
(keywords, year constraints, per-source query parameters).
``format_citation(record, style="apa")`` and
``format_results(payload_or_records, *, style="apa", max_items=10)`` render
citations.  ``format_results`` lives in this module under its own name and
does not change ``partner.knowledge.searcher.format_results``.
``search_and_record(...)`` searches and records top results through the
existing dialogue Recorder.

Unified record fields: ``title, authors, year, venue, url, doi, abstract,
source, score, retrieved_at, query`` plus ``id, type, license,
citation_count, also_in``.

Providers
---------
* ``arxiv`` - Atom API (no key)
* ``crossref`` - works API (no key; polite ``mailto=`` when a contact is set)
* ``openalex`` - works API (no key; polite ``mailto=`` when a contact is set)
* ``semantic_scholar`` - Graph API (no key; optional ``S2_API_KEY``)
* ``web`` - optional generic web-search adapter, OFF by default and only
  active when it is explicitly listed in ``sources`` AND
  ``PARTNER_WEB_SEARCH_URL`` (or ``web_search_url=``) is configured.

Environment variables (all optional, no hardcoded credentials):
``S2_API_KEY`` / ``SEMANTIC_SCHOLAR_API_KEY``, ``PARTNER_RESEARCH_EMAIL``,
``OPENALEX_MAILTO``, ``CROSSREF_MAILTO``, ``PARTNER_WEB_SEARCH_URL``,
``PARTNER_WEB_SEARCH_KEY``, ``PARTNER_EXTERNAL_SEARCH_TIMEOUT`` (default 20s),
``PARTNER_EXTERNAL_SEARCH_RETRIES`` (default 2 -> up to 3 attempts),
``PARTNER_EXTERNAL_SEARCH_LIMIT`` (default 10, max 50; used when ``limit`` is
not passed),
``PARTNER_EXTERNAL_SEARCH_CACHE_TTL`` (default 86400s),
``PARTNER_EXTERNAL_SEARCH_CACHE_MAX_ENTRIES`` (default 200).

Reliability
-----------
* per-source rate limiting (minimum interval between HTTP attempts),
* HTTP 429 honours ``Retry-After`` (clamped) otherwise exponential backoff;
  5xx and transport failures retry with the same bounded backoff,
* bounded retry count, single socket timeout covering connect + read,
* per-source failure isolation (one provider failing never drops the others),
* in-process cache plus an optional bounded JSON cache under
  ``<workspace>/state/knowledge/external_search_cache.json`` keyed by query,
  source set, limit, year filters and workspace,
* offline fallback: ``allow_network=False`` serves cached results (flagged
  stale when past TTL) or returns an honest empty result with error info;
  stale cache is also used when every live provider fails and no live result
  exists,
* no network at import time; the HTTP transport is injectable for tests.

No API keys are logged, and error messages never include request headers.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import logging
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants and vocabulary
# ---------------------------------------------------------------------------

DEFAULT_SOURCES: tuple[str, ...] = ("arxiv", "crossref", "openalex", "semantic_scholar")
SUPPORTED_SOURCES: tuple[str, ...] = ("arxiv", "crossref", "openalex", "semantic_scholar", "web")
SOURCE_WEIGHTS: dict[str, float] = {
    "arxiv": 0.95,
    "openalex": 0.90,
    "semantic_scholar": 0.90,
    "crossref": 0.85,
    "web": 0.70,
}
SOURCE_MIN_INTERVALS: dict[str, float] = {
    "arxiv": 3.0,
    "crossref": 0.2,
    "openalex": 0.15,
    "semantic_scholar": 1.0,
    "web": 0.5,
}

DEFAULT_TIMEOUT = 20.0
DEFAULT_RETRIES = 2
DEFAULT_CACHE_TTL = 24 * 60 * 60.0
DEFAULT_CACHE_MAX_ENTRIES = 200
MAX_RETRY_AFTER = 15.0
MAX_BACKOFF = 8.0
BACKOFF_BASE = 0.5
MAX_ABSTRACT_CHARS = 1200
MAX_TITLE_CHARS = 500

ARXIV_URL = "https://export.arxiv.org/api/query"
CROSSREF_URL = "https://api.crossref.org/works"
OPENALEX_URL = "https://api.openalex.org/works"
SEMANTIC_SCHOLAR_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
PROJECT_URL = "https://github.com/zty522/partner"

# Provider receipt status vocabulary (aligned with the existing search seam:
# ready | empty | error, extended with throttled | unavailable | unconfigured
# | cached).  Per-source error codes are finer grained than this.
STATUS_READY = "ready"
STATUS_EMPTY = "empty"
STATUS_THROTTLED = "throttled"
STATUS_UNAVAILABLE = "unavailable"
STATUS_UNCONFIGURED = "unconfigured"
STATUS_ERROR = "error"
STATUS_CACHED = "cached"

# State used by tests and by callers that need deterministic behaviour.
_sleep = time.sleep
_monotonic = time.monotonic
_wall_clock = time.time
_transport_hook: Callable[..., "HttpResponse"] | None = None


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------


@dataclass
class HttpResponse:
    """Minimal HTTP response shape returned by transports."""

    status: int
    body: bytes | str = b""
    headers: Mapping[str, str] = field(default_factory=dict)
    url: str = ""


class SourceError(Exception):
    """A provider failure with a machine-readable code."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "source_error",
        status: int = 0,
        retryable: bool = False,
        attempts: int = 1,
    ) -> None:
        super().__init__(message)
        self.message = str(message)
        self.code = str(code)
        self.status = int(status or 0)
        self.retryable = bool(retryable)
        self.attempts = max(1, int(attempts or 1))

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "status": self.status,
            "attempts": self.attempts,
            "retryable": self.retryable,
        }


def _lower_headers(headers: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    if headers is None:
        return result
    try:
        items = headers.items()
    except AttributeError:
        return result
    for key, value in items:
        try:
            result[str(key).lower()] = str(value)
        except Exception:  # noqa: BLE001 - header noise is never fatal
            continue
    return result


def _header(headers: Mapping[str, str] | None, name: str) -> str:
    if not headers:
        return ""
    lower = name.lower()
    try:
        items = headers.items()
    except AttributeError:
        return ""
    for key, value in items:
        if str(key).lower() == lower:
            return str(value or "")
    return ""


def urllib_transport(
    url: str, headers: Mapping[str, str], timeout: float, body: bytes | None = None
) -> HttpResponse:
    """Default HTTP transport (stdlib only).  Non-2xx statuses are data."""
    request = urllib.request.Request(
        url,
        data=body,
        headers=dict(headers or {}),
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:  # noqa: S310 - https providers
            raw = response.read(2_000_000)
            return HttpResponse(
                status=int(getattr(response, "status", 200) or 200),
                body=raw,
                headers=_lower_headers(getattr(response, "headers", None)),
                url=str(response.geturl() or url),
            )
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(500_000)
        except Exception:  # noqa: BLE001 - body is optional
            raw = b""
        return HttpResponse(
            status=int(exc.code or 0),
            body=raw,
            headers=_lower_headers(exc.headers),
            url=url,
        )


def _decode_body(body: Any) -> str:
    if isinstance(body, (bytes, bytearray)):
        return bytes(body).decode("utf-8", "replace")
    return str(body or "")


# ---------------------------------------------------------------------------
# Rate limiting, retries and backoff
# ---------------------------------------------------------------------------


class RateLimiter:
    """Minimum-interval limiter for one provider."""

    def __init__(self, min_interval: float) -> None:
        self.min_interval = max(0.0, float(min_interval))
        self._last: float | None = None
        self._lock = threading.Lock()

    def wait(self) -> float:
        if self.min_interval <= 0:
            return 0.0
        with self._lock:
            now = _monotonic()
            delay = 0.0 if self._last is None else max(0.0, self.min_interval - (now - self._last))
            if delay > 0:
                _sleep(delay)
                now = _monotonic()
            self._last = now
            return delay

    def reset(self) -> None:
        with self._lock:
            self._last = None


_RATE_LIMITERS: dict[str, RateLimiter] = {}
_RATE_LIMITS_LOCK = threading.Lock()


def _rate_limiter(source: str) -> RateLimiter:
    with _RATE_LIMITS_LOCK:
        limiter = _RATE_LIMITERS.get(source)
        if limiter is None:
            limiter = RateLimiter(SOURCE_MIN_INTERVALS.get(source, 1.0))
            _RATE_LIMITERS[source] = limiter
        return limiter


def reset_rate_limits() -> None:
    """Clear per-source limiter state (tests / benchmark isolation)."""
    with _RATE_LIMITS_LOCK:
        for limiter in _RATE_LIMITERS.values():
            limiter.reset()
        _RATE_LIMITERS.clear()


def _parse_retry_after(headers: Mapping[str, str] | None) -> float | None:
    raw = _header(headers, "retry-after").strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime

        parsed = parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0.0, parsed.timestamp() - _wall_clock())
    except Exception:  # noqa: BLE001 - unparseable header is ignored
        return None


def _retryable_transport_error(exc: Exception) -> SourceError:
    if isinstance(exc, (TimeoutError, getattr(__import__("socket"), "timeout", TimeoutError))):
        return SourceError(f"timeout: {type(exc).__name__}", code="timeout", retryable=True)
    if isinstance(exc, (urllib.error.URLError, OSError)):
        return SourceError(
            f"network error: {type(exc).__name__}: {str(exc)[:180]}",
            code="network_error",
            retryable=True,
        )
    return SourceError(
        f"transport error: {type(exc).__name__}: {str(exc)[:180]}",
        code="transport_error",
        retryable=False,
    )


def _fetch_with_retry(
    source: str,
    url: str,
    headers: Mapping[str, str],
    *,
    transport: Callable[..., HttpResponse],
    timeout: float,
    retries: int,
    max_retry_after: float = MAX_RETRY_AFTER,
    body: bytes | None = None,
) -> tuple[HttpResponse, int]:
    """Perform one GET/POST with bounded retries and backoff.

    ``timeout`` is passed to the transport as the socket timeout, so it covers
    both connect and read on the default urllib transport.
    """
    attempts = 0
    delay = BACKOFF_BASE
    last_error: SourceError | None = None
    for attempt in range(max(0, int(retries)) + 1):
        attempts = attempt + 1
        try:
            _rate_limiter(source).wait()
        except Exception:  # noqa: BLE001 - a broken limiter must not break search
            pass
        response: HttpResponse | None = None
        try:
            response = transport(url, dict(headers), float(timeout), body)
        except Exception as exc:  # noqa: BLE001 - classify transport failures
            error = _retryable_transport_error(exc)
            error.attempts = attempts
            last_error = error
        else:
            status = int(getattr(response, "status", 0) or 0)
            if 200 <= status < 300:
                return response, attempts
            if status == 429:
                error = SourceError(
                    f"HTTP 429 from {source}",
                    code="rate_limited",
                    status=429,
                    retryable=True,
                    attempts=attempts,
                )
            elif status >= 500:
                error = SourceError(
                    f"HTTP {status} from {source}",
                    code="http_error",
                    status=status,
                    retryable=True,
                    attempts=attempts,
                )
            else:
                raise SourceError(
                    f"HTTP {status} from {source}",
                    code="http_error",
                    status=status,
                    retryable=False,
                    attempts=attempts,
                )
            last_error = error
        if last_error is not None and not last_error.retryable:
            break
        if attempt >= max(0, int(retries)):
            break
        wait = delay
        if last_error is not None and last_error.code == "rate_limited":
            retry_after = _parse_retry_after(response.headers if response is not None else None)
            if retry_after is not None:
                wait = retry_after
        wait = max(0.0, min(float(wait), float(max_retry_after)))
        if wait > 0:
            _sleep(wait)
        delay = min(delay * 2.0, MAX_BACKOFF)
    if last_error is None:
        last_error = SourceError(f"request failed for {source}", code="network_error", retryable=True)
    last_error.attempts = attempts
    raise last_error


def _fetch_json(
    source: str,
    url: str,
    params: Mapping[str, Any],
    headers: Mapping[str, str],
    *,
    transport: Callable[..., HttpResponse],
    timeout: float,
    retries: int,
    max_retry_after: float = MAX_RETRY_AFTER,
) -> tuple[Any, int]:
    full_url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(
        {key: str(value) for key, value in params.items() if value is not None}
    )
    response, attempts = _fetch_with_retry(
        source,
        full_url,
        headers,
        transport=transport,
        timeout=timeout,
        retries=retries,
        max_retry_after=max_retry_after,
    )
    text = _decode_body(response.body)
    try:
        return json.loads(text), attempts
    except (TypeError, ValueError) as exc:
        raise SourceError(
            f"invalid JSON response from {source}: {str(exc)[:120]}",
            code="invalid_response",
            attempts=attempts,
        ) from exc


def _fetch_text(
    source: str,
    url: str,
    params: Mapping[str, Any],
    headers: Mapping[str, str],
    *,
    transport: Callable[..., HttpResponse],
    timeout: float,
    retries: int,
    max_retry_after: float = MAX_RETRY_AFTER,
) -> tuple[str, int]:
    full_url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(
        {key: str(value) for key, value in params.items() if value is not None}
    )
    response, attempts = _fetch_with_retry(
        source,
        full_url,
        headers,
        transport=transport,
        timeout=timeout,
        retries=retries,
        max_retry_after=max_retry_after,
    )
    return _decode_body(response.body), attempts


# ---------------------------------------------------------------------------
# Text / query normalization
# ---------------------------------------------------------------------------

_STOPWORDS = frozenset(
    """
    the a an of and or for to in on with by from is are was were be been being
    this that these those as at it its into than then we our their about
    recent latest papers paper literature survey review reviews article
    articles study studies publication publications using based via over under
    between find search look up show me please
    """.split()
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def _collapse(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _clean_text(text: Any) -> str:
    raw = str(text or "")
    raw = re.sub(r"<[^>]+>", " ", raw)
    raw = html.unescape(raw)
    return _collapse(raw)


def _end_period(text: str) -> str:
    text = str(text or "").strip()
    if not text:
        return ""
    return text if text[-1] in ".?!" else text + "."


def _normalize_query(query: Any) -> str:
    return _collapse(query).lower()


def _normalize_doi(value: Any) -> str:
    text = str(value or "").strip()
    match = re.search(r"(10\.\d{4,9}/[^\s\"<>]+)", text, flags=re.IGNORECASE)
    if not match:
        return ""
    return match.group(1).rstrip(".,;)]}").lower()


def _normalize_title(title: Any) -> str:
    text = _clean_text(title).lower()
    text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", text)
    return _collapse(text)


def _ascii_terms(text: Any) -> list[str]:
    out: list[str] = []
    for raw in re.findall(r"[A-Za-z][A-Za-z0-9._-]{1,}", str(text or "")):
        candidates = [raw.lower()] + re.split(r"[._-]+", raw.lower())
        for word in candidates:
            word = word.strip("._-")
            if len(word) < 2 or word in _STOPWORDS:
                continue
            if word not in out:
                out.append(word)
    return out


def _cjk_terms(text: Any) -> list[str]:
    out: list[str] = []
    for run in _CJK_RE.findall(str(text or "")):
        grams = [run] if len(run) == 1 else [run[i : i + 2] for i in range(len(run) - 1)]
        for gram in grams:
            if gram not in out:
                out.append(gram)
    return out


def _query_terms(text: Any) -> dict[str, Any]:
    ascii_terms = _ascii_terms(text)
    cjk_terms = _cjk_terms(text)
    if ascii_terms and cjk_terms:
        language = "mixed"
    elif cjk_terms:
        language = "cjk"
    elif ascii_terms:
        language = "en"
    else:
        language = "unknown"
    return {
        "ascii": ascii_terms,
        "cjk": cjk_terms,
        "keywords": ascii_terms + cjk_terms,
        "language": language,
    }


def _doc_terms(text: Any) -> set[str]:
    return set(_ascii_terms(text)) | set(_cjk_terms(text))


def _norm_year(value: Any) -> int | None:
    try:
        year = int(value)
    except (TypeError, ValueError):
        match = re.search(r"(?:19|20)\d{2}", str(value or ""))
        if not match:
            return None
        year = int(match.group(0))
    if 1800 <= year <= 2100:
        return year
    return None


def _year_from_date(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _norm_year(value)
    match = re.search(r"(?:19|20)\d{2}", str(value or ""))
    return _norm_year(match.group(0)) if match else None


def _strip_year_constraints(text: str) -> tuple[str, int | None, int | None]:
    """Pull explicit year constraints out of a free-text query."""
    cleaned = str(text or "")
    year_from: int | None = None
    year_to: int | None = None
    year_token = r"(?<!\d)((?:19|20)\d{2})(?!\d)"

    range_patterns = (
        r"(?i)\bbetween\s+" + year_token + r"\s+and\s+" + year_token,
        year_token + r"\s*年?\s*(?:-|–|—|~|to|至|到)\s*" + year_token + r"\s*年?",
    )
    for pattern in range_patterns:
        match = re.search(pattern, cleaned)
        if not match:
            continue
        first, second = int(match.group(1)), int(match.group(2))
        year_from, year_to = (first, second) if first <= second else (second, first)
        cleaned = cleaned[: match.start()] + " " + cleaned[match.end() :]
        break

    if year_from is None and year_to is None:
        since_patterns = (
            r"(?i)\b(?:since|after|from|starting(?:\s+in)?)\s+" + year_token,
            year_token + r"\s*年?\s*(?:以来|以后|之后|起)",
        )
        for pattern in since_patterns:
            match = re.search(pattern, cleaned)
            if not match:
                continue
            year_from = int(match.group(1))
            cleaned = cleaned[: match.start()] + " " + cleaned[match.end() :]
            break

    if year_from is None and year_to is None:
        before_patterns = (
            r"(?i)\b(?:before|prior\s+to|earlier\s+than)\s+" + year_token,
            year_token + r"\s*年?\s*(?:以前|之前)",
            r"(?i)\b(?:until|up\s+to|through|throughout)\s+" + year_token,
            year_token + r"\s*年?\s*(?:截至|截止)",
        )
        for index, pattern in enumerate(before_patterns):
            match = re.search(pattern, cleaned)
            if not match:
                continue
            year = int(match.group(1))
            year_to = year - 1 if index < 2 else year
            cleaned = cleaned[: match.start()] + " " + cleaned[match.end() :]
            break

    if year_from is None and year_to is None:
        years = sorted({int(value) for value in re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", cleaned)})
        if years:
            year_from, year_to = years[0], years[-1]

    cleaned = re.sub(r"(?<!\d)(?:19|20)\d{2}\s*年?(?!\d)", " ", cleaned)
    cleaned = re.sub(
        r"(?i)\b(?:please|find|search|look\s+up|show\s+me|papers?|literature|survey|reviews?|articles?|publications?)\b",
        " ",
        cleaned,
    )
    cleaned = re.sub(
        r"帮我|请问?|请|调研|查找|搜索|搜一下|找一下|看看|关于|相关|方面|最新|最近|代表性|重要|论文|文献|资料|文章|综述|的",
        " ",
        cleaned,
    )
    cleaned = _collapse(cleaned).strip(" ,;:，；：")
    return cleaned, _norm_year(year_from), _norm_year(year_to)


def _escape_query_term(term: str) -> str:
    return str(term or "").replace('"', " ").strip()


def build_query_plan(
    query: Any,
    *,
    sources: Sequence[str] | None = None,
    limit: int = 10,
    year_from: int | None = None,
    year_to: int | None = None,
) -> dict[str, Any]:
    """Turn a free-text topic / research question into per-source queries.

    Years are stripped from the query text and become date constraints where
    the provider supports them (crossref / openalex / semantic_scholar) plus a
    soft result-side filter.  Explicit ``year_from`` / ``year_to`` win over
    years parsed from the text.  CJK-only queries keep their CJK text for
    full-text style providers and provide CJK bigrams as keywords.
    """
    raw = _collapse(query)
    cleaned, parsed_from, parsed_to = _strip_year_constraints(raw)
    explicit_from = _norm_year(year_from)
    explicit_to = _norm_year(year_to)
    yf = explicit_from if explicit_from is not None else parsed_from
    yt = explicit_to if explicit_to is not None else parsed_to
    if yf is not None and yt is not None and yf > yt:
        yf, yt = yt, yf

    terms = _query_terms(cleaned or raw)
    requested = list(DEFAULT_SOURCES) if sources is None else [str(s).strip().lower() for s in sources if str(s).strip()]
    search_text = cleaned or raw
    bibliographic = search_text or raw

    arxiv_terms = terms["ascii"][:8] or terms["cjk"][:8]
    if arxiv_terms:
        arxiv_query = " AND ".join(f'all:"{_escape_query_term(term)}"' for term in arxiv_terms)
    elif search_text:
        arxiv_query = f'all:"{_escape_query_term(search_text)}"'
    else:
        arxiv_query = ""

    crossref_params: dict[str, str] = {"query.bibliographic": bibliographic}
    openalex_params: dict[str, str] = {"search": bibliographic}
    if yf or yt:
        crossref_parts = []
        if yf:
            crossref_parts.append(f"from-pub-date:{yf}-01-01")
        if yt:
            crossref_parts.append(f"until-pub-date:{yt}-12-31")
        if crossref_parts:
            crossref_params["filter"] = ",".join(crossref_parts)
        openalex_parts = []
        if yf:
            openalex_parts.append(f"from_publication_date:{yf}-01-01")
        if yt:
            openalex_parts.append(f"to_publication_date:{yt}-12-31")
        if openalex_parts:
            openalex_params["filter"] = ",".join(openalex_parts)

    s2_params: dict[str, str] = {"query": bibliographic}
    if yf and yt:
        s2_params["year"] = f"{yf}-{yt}"
    elif yf:
        s2_params["year"] = f"{yf}-"
    elif yt:
        s2_params["year"] = f"-{yt}"

    params_by_source = {
        "arxiv": {"search_query": arxiv_query},
        "crossref": crossref_params,
        "openalex": openalex_params,
        "semantic_scholar": s2_params,
        "web": {"query": bibliographic},
    }
    return {
        "query": raw,
        "normalized_query": _normalize_query(raw),
        "search_text": search_text,
        "keywords": terms["keywords"],
        "ascii_terms": terms["ascii"],
        "cjk_terms": terms["cjk"],
        "language": terms["language"],
        "year_from": yf,
        "year_to": yt,
        "sources": requested,
        "limit": int(limit),
        "source_params": {name: params_by_source[name] for name in requested if name in params_by_source},
    }


# ---------------------------------------------------------------------------
# Unified records and scoring
# ---------------------------------------------------------------------------


def _coerce_year(value: Any) -> int | None:
    return _norm_year(value)


def _record_id(doi: str, title: str) -> str:
    if doi:
        return "doi:" + doi
    digest = hashlib.sha1(_normalize_title(title).encode("utf-8")).hexdigest()[:16]
    return "title:" + digest


def _make_record(
    *,
    source: str,
    title: Any,
    authors: Iterable[Any] | str | None = None,
    year: Any = None,
    venue: Any = "",
    url: Any = "",
    doi: Any = "",
    abstract: Any = "",
    citation_count: Any = None,
    type: Any = "unknown",  # noqa: A002 - record field name
    license: Any = "",  # noqa: A002 - record field name
) -> dict[str, Any] | None:
    clean_title = _clean_text(title)[:MAX_TITLE_CHARS]
    if not clean_title:
        return None
    clean_doi = _normalize_doi(doi)
    clean_url = str(url or "").strip()
    if clean_url and not clean_url.startswith(("http://", "https://")):
        clean_url = ""
    if not clean_url and clean_doi:
        clean_url = "https://doi.org/" + clean_doi
    if not clean_url:
        return None

    if isinstance(authors, str):
        raw_authors: Iterable[Any] = [authors]
    elif authors is None:
        raw_authors = []
    else:
        raw_authors = list(authors)
    clean_authors: list[str] = []
    for author in raw_authors:
        name = _clean_text(author)
        if name and name not in clean_authors:
            clean_authors.append(name)
    clean_authors = clean_authors[:25]

    clean_abstract = _clean_text(abstract)[:MAX_ABSTRACT_CHARS]
    try:
        citation_int = int(citation_count) if citation_count is not None else None
    except (TypeError, ValueError):
        citation_int = None

    return {
        "id": _record_id(clean_doi, clean_title),
        "title": clean_title,
        "authors": clean_authors,
        "year": _coerce_year(year),
        "venue": _clean_text(venue)[:200],
        "url": clean_url,
        "doi": clean_doi,
        "abstract": clean_abstract,
        "source": str(source),
        "score": 0.0,
        "retrieved_at": "",
        "query": "",
        "type": _clean_text(type or "unknown").lower() or "unknown",
        "license": _clean_text(license),
        "citation_count": citation_int,
        "also_in": [],
    }


def score_record(
    record: Mapping[str, Any],
    keywords: Iterable[str],
    *,
    reference_year: int,
    source_weight: float | None = None,
) -> float:
    """Deterministic 0..1 score: overlap + recency + citations + source weight."""
    terms = {str(term) for term in keywords if str(term)}
    hay = f"{record.get('title') or ''} {record.get('abstract') or ''}"
    doc = _doc_terms(hay)
    overlap = len(terms & doc) / len(terms) if terms else 0.0

    recent = 0.0
    year = record.get("year")
    if isinstance(year, int) and year <= reference_year + 1:
        recent = max(0.0, 1.0 - max(0, reference_year - year) / 15.0)

    citations = 0.0
    count = record.get("citation_count")
    if isinstance(count, (int, float)) and count > 0:
        citations = min(1.0, math.log1p(float(count)) / math.log1p(1000.0))

    weight = SOURCE_WEIGHTS.get(str(record.get("source") or ""), 0.7) if source_weight is None else float(source_weight)
    score = 0.6 * overlap + 0.2 * recent + 0.1 * citations + 0.1 * max(0.0, min(1.0, weight))
    return round(score, 6)


def _finalize_results(
    records: list[dict[str, Any]],
    plan: Mapping[str, Any],
    limit: int,
    reference_year: int,
    retrieved_at: str,
) -> list[dict[str, Any]]:
    source_order = list(plan.get("sources") or [])
    source_rank = {name: index for index, name in enumerate(source_order)}
    keywords = list(plan.get("keywords") or [])
    year_from = plan.get("year_from")
    year_to = plan.get("year_to")

    scored: list[dict[str, Any]] = []
    for raw_record in records:
        record = dict(raw_record)
        year = record.get("year")
        if isinstance(year, int):
            if year_from is not None and year < int(year_from):
                continue
            if year_to is not None and year > int(year_to):
                continue
        record["query"] = str(plan.get("query") or "")
        record["retrieved_at"] = retrieved_at
        record["score"] = score_record(record, keywords, reference_year=reference_year)
        scored.append(record)

    scored.sort(
        key=lambda row: (
            -float(row.get("score") or 0.0),
            source_rank.get(str(row.get("source") or ""), 99),
            -(row.get("year") or 0),
            _normalize_title(row.get("title")),
            str(row.get("id") or ""),
        )
    )

    deduped: list[dict[str, Any]] = []
    seen_doi: dict[str, dict[str, Any]] = {}
    seen_title: dict[str, dict[str, Any]] = {}
    for record in scored:
        doi = str(record.get("doi") or "")
        title_key = _normalize_title(record.get("title"))
        if len(title_key) < 12:
            title_key = ""
        existing = seen_doi.get(doi) if doi else None
        if existing is None and title_key:
            existing = seen_title.get(title_key)
        if existing is not None:
            other_source = str(record.get("source") or "")
            if other_source and other_source != existing.get("source"):
                merged = set(existing.get("also_in") or []) | {other_source}
                existing["also_in"] = sorted(merged)
            if not existing.get("abstract") and record.get("abstract"):
                existing["abstract"] = record["abstract"]
            if existing.get("citation_count") is None and record.get("citation_count") is not None:
                existing["citation_count"] = record["citation_count"]
            if not existing.get("doi") and record.get("doi"):
                existing["doi"] = record["doi"]
                existing["id"] = "doi:" + str(record["doi"])
                seen_doi.setdefault(str(record["doi"]), existing)
            continue
        deduped.append(record)
        if doi:
            seen_doi.setdefault(doi, record)
        if title_key:
            seen_title.setdefault(title_key, record)

    return deduped[: max(1, int(limit))]


# ---------------------------------------------------------------------------
# Provider adapters
# ---------------------------------------------------------------------------

_ARXIV_NS = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def _base_headers(user_agent: str) -> dict[str, str]:
    return {
        "User-Agent": user_agent,
        "Accept": "application/json, application/atom+xml;q=0.9, */*;q=0.1",
    }


def _child_text(element: ET.Element, *paths: str) -> str:
    for path in paths:
        child = element.find(path, _ARXIV_NS) if ":" in path else element.find(path)
        if child is not None and child.text:
            return child.text
    return ""


def _parse_arxiv_atom(text: str, query: str, limit: int) -> list[dict[str, Any]]:
    root = ET.fromstring(text)
    entries = root.findall("a:entry", _ARXIV_NS)
    if not entries and not str(root.tag or "").startswith("{"):
        entries = root.findall("entry")
    records: list[dict[str, Any]] = []
    for entry in entries[: max(1, int(limit))]:
        title = _child_text(entry, "a:title", "title")
        identifier = _child_text(entry, "a:id", "id").strip()
        if not title or not identifier:
            continue
        url = identifier.replace("http://", "https://", 1) if identifier.startswith("http://") else identifier
        authors = []
        for author in entry.findall("a:author", _ARXIV_NS) or entry.findall("author"):
            name = _child_text(author, "a:name", "name")
            if name:
                authors.append(name)
        published = _child_text(entry, "a:published", "published")
        year = _norm_year(published[:4]) if len(published) >= 4 else None
        journal_ref = _child_text(entry, "arxiv:journal_ref", "journal_ref")
        doi = _child_text(entry, "arxiv:doi", "doi")
        license_text = _child_text(entry, "arxiv:license", "license")
        record = _make_record(
            source="arxiv",
            title=title,
            authors=authors,
            year=year,
            venue=journal_ref or "arXiv",
            url=url,
            doi=doi,
            abstract=_child_text(entry, "a:summary", "summary"),
            type="preprint",
            license=license_text,
        )
        if record is not None:
            record["query"] = query
            records.append(record)
    return records


def _search_arxiv(
    plan: Mapping[str, Any],
    limit: int,
    *,
    timeout: float,
    transport: Callable[..., HttpResponse],
    user_agent: str,
    retries: int,
    max_retry_after: float,
) -> tuple[list[dict[str, Any]], int]:
    params = {
        "search_query": (plan.get("source_params") or {}).get("arxiv", {}).get("search_query", ""),
        "start": "0",
        "max_results": str(max(1, min(int(limit), 50))),
        "sortBy": "relevance",
        "sortOrder": "descending",
    }
    text, attempts = _fetch_text(
        "arxiv",
        ARXIV_URL,
        params,
        _base_headers(user_agent),
        transport=transport,
        timeout=timeout,
        retries=retries,
        max_retry_after=max_retry_after,
    )
    try:
        return _parse_arxiv_atom(text, str(plan.get("query") or ""), limit), attempts
    except ET.ParseError as exc:
        raise SourceError(
            f"invalid arXiv Atom response: {str(exc)[:120]}",
            code="invalid_response",
            attempts=attempts,
        ) from exc


def _crossref_year(item: Mapping[str, Any]) -> int | None:
    for key in ("issued", "published-print", "published-online", "published"):
        value = item.get(key)
        if not isinstance(value, Mapping):
            continue
        date_parts = value.get("date-parts")
        if isinstance(date_parts, list) and date_parts and isinstance(date_parts[0], list) and date_parts[0]:
            year = _norm_year(date_parts[0][0])
            if year is not None:
                return year
    return None


def _search_crossref(
    plan: Mapping[str, Any],
    limit: int,
    *,
    timeout: float,
    transport: Callable[..., HttpResponse],
    user_agent: str,
    retries: int,
    max_retry_after: float,
    contact_email: str,
) -> tuple[list[dict[str, Any]], int]:
    params = dict((plan.get("source_params") or {}).get("crossref", {}))
    params["rows"] = str(max(1, min(int(limit), 50)))
    params["select"] = ("DOI,title,author,issued,published,abstract,URL,container-title,"
                        "type,license,is-referenced-by-count")
    if contact_email:
        params["mailto"] = contact_email
    data, attempts = _fetch_json(
        "crossref",
        CROSSREF_URL,
        params,
        _base_headers(user_agent),
        transport=transport,
        timeout=timeout,
        retries=retries,
        max_retry_after=max_retry_after,
    )
    items = ((data or {}).get("message") or {}).get("items") if isinstance(data, Mapping) else None
    records: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        title = item.get("title")
        if isinstance(title, list):
            title = title[0] if title else ""
        authors: list[str] = []
        for author in item.get("author") or []:
            if not isinstance(author, Mapping):
                continue
            name = " ".join(
                part for part in (str(author.get("given") or "").strip(), str(author.get("family") or "").strip()) if part
            )
            if not name:
                name = str(author.get("name") or "").strip()
            if name:
                authors.append(name)
        venue = item.get("container-title")
        if isinstance(venue, list):
            venue = venue[0] if venue else ""
        license_text = ""
        licenses = item.get("license")
        if isinstance(licenses, list):
            for entry in licenses:
                if isinstance(entry, Mapping) and entry.get("URL"):
                    license_text = str(entry.get("URL"))
                    break
        record = _make_record(
            source="crossref",
            title=title,
            authors=authors,
            year=_crossref_year(item),
            venue=venue,
            url=item.get("URL") or "",
            doi=item.get("DOI") or "",
            abstract=item.get("abstract") or "",
            citation_count=item.get("is-referenced-by-count"),
            type=item.get("type") or "unknown",
            license=license_text,
        )
        if record is not None:
            records.append(record)
    return records, attempts


def _abstract_from_inverted_index(index: Any, max_chars: int = MAX_ABSTRACT_CHARS) -> str:
    if not isinstance(index, Mapping) or not index:
        return ""
    pairs: list[tuple[int, str]] = []
    for word, positions in index.items():
        if not isinstance(positions, (list, tuple)):
            continue
        for position in positions:
            if isinstance(position, int):
                pairs.append((position, str(word)))
    pairs.sort(key=lambda entry: entry[0])
    return _collapse(" ".join(word for _, word in pairs))[:max_chars]


def _search_openalex(
    plan: Mapping[str, Any],
    limit: int,
    *,
    timeout: float,
    transport: Callable[..., HttpResponse],
    user_agent: str,
    retries: int,
    max_retry_after: float,
    contact_email: str,
) -> tuple[list[dict[str, Any]], int]:
    params = dict((plan.get("source_params") or {}).get("openalex", {}))
    params["per-page"] = str(max(1, min(int(limit), 50)))
    if contact_email:
        params["mailto"] = contact_email
    data, attempts = _fetch_json(
        "openalex",
        OPENALEX_URL,
        params,
        _base_headers(user_agent),
        transport=transport,
        timeout=timeout,
        retries=retries,
        max_retry_after=max_retry_after,
    )
    works = data.get("results") if isinstance(data, Mapping) else None
    records: list[dict[str, Any]] = []
    for work in works or []:
        if not isinstance(work, Mapping):
            continue
        title = work.get("title") or work.get("display_name") or ""
        authors: list[str] = []
        for authorship in work.get("authorships") or []:
            if not isinstance(authorship, Mapping):
                continue
            author = authorship.get("author") if isinstance(authorship.get("author"), Mapping) else {}
            name = str(author.get("display_name") or authorship.get("raw_author_name") or "").strip()
            if name:
                authors.append(name)
        venue = ""
        primary = work.get("primary_location") if isinstance(work.get("primary_location"), Mapping) else {}
        source_info = primary.get("source") if isinstance(primary.get("source"), Mapping) else {}
        venue = str(source_info.get("display_name") or "")
        if not venue:
            host = work.get("host_venue") if isinstance(work.get("host_venue"), Mapping) else {}
            venue = str(host.get("display_name") or "")
        doi = work.get("doi") or ""
        url = ""
        if isinstance(primary, Mapping):
            url = str(primary.get("landing_page_url") or "")
        if not url and isinstance(primary.get("source"), Mapping):
            url = str(primary["source"].get("homepage_url") or "")
        if not url:
            url = str(work.get("id") or "")
        license_text = ""
        for license_holder in (primary, work.get("best_oa_location") or {}):
            if isinstance(license_holder, Mapping) and license_holder.get("license"):
                license_text = str(license_holder.get("license"))
                break
        record = _make_record(
            source="openalex",
            title=title,
            authors=authors,
            year=work.get("publication_year"),
            venue=venue,
            url=url,
            doi=doi,
            abstract=_abstract_from_inverted_index(work.get("abstract_inverted_index")),
            citation_count=work.get("cited_by_count"),
            type=work.get("type") or "unknown",
            license=license_text,
        )
        if record is not None:
            records.append(record)
    return records, attempts


def _search_semantic_scholar(
    plan: Mapping[str, Any],
    limit: int,
    *,
    timeout: float,
    transport: Callable[..., HttpResponse],
    user_agent: str,
    retries: int,
    max_retry_after: float,
    api_key: str,
) -> tuple[list[dict[str, Any]], int]:
    params = dict((plan.get("source_params") or {}).get("semantic_scholar", {}))
    params["limit"] = str(max(1, min(int(limit), 50)))
    params["fields"] = ("title,authors,year,url,abstract,externalIds,venue,citationCount,"
                        "publicationTypes,openAccessPdf")

    def _fetch(api_key_value: str) -> tuple[Any, int]:
        headers = _base_headers(user_agent)
        if api_key_value:
            headers["x-api-key"] = api_key_value
        return _fetch_json(
            "semantic_scholar",
            SEMANTIC_SCHOLAR_URL,
            params,
            headers,
            transport=transport,
            timeout=timeout,
            retries=retries,
            max_retry_after=max_retry_after,
        )

    attempts = 0
    try:
        data, used = _fetch(api_key)
        attempts += used
    except SourceError as exc:
        # A rejected optional key must not hide the keyless pool.  Retry once
        # without the key; this is per call and never persisted.
        if not api_key or exc.status not in (401, 403):
            raise
        try:
            data, used = _fetch("")
        except SourceError as retry_exc:
            retry_exc.attempts += exc.attempts
            raise
        attempts += used + exc.attempts
    rows = data.get("data") if isinstance(data, Mapping) else None
    records: list[dict[str, Any]] = []
    for paper in rows or []:
        if not isinstance(paper, Mapping):
            continue
        authors = []
        for author in paper.get("authors") or []:
            if isinstance(author, Mapping) and author.get("name"):
                authors.append(str(author.get("name")))
        external = paper.get("externalIds") if isinstance(paper.get("externalIds"), Mapping) else {}
        types = paper.get("publicationTypes") or []
        paper_type = str(types[0]).lower() if isinstance(types, list) and types else "unknown"
        open_pdf = paper.get("openAccessPdf") if isinstance(paper.get("openAccessPdf"), Mapping) else {}
        record = _make_record(
            source="semantic_scholar",
            title=paper.get("title") or "",
            authors=authors,
            year=paper.get("year"),
            venue=paper.get("venue") or "",
            url=paper.get("url") or "",
            doi=external.get("DOI") or "",
            abstract=paper.get("abstract") or "",
            citation_count=paper.get("citationCount"),
            type=paper_type,
            license=open_pdf.get("license") or "",
        )
        if record is not None:
            records.append(record)
    return records, attempts


def _search_web(
    plan: Mapping[str, Any],
    limit: int,
    *,
    timeout: float,
    transport: Callable[..., HttpResponse],
    user_agent: str,
    retries: int,
    max_retry_after: float,
    config: Mapping[str, str],
) -> tuple[list[dict[str, Any]], int]:
    query = str((plan.get("source_params") or {}).get("web", {}).get("query") or plan.get("search_text") or "")
    payload = {"query": query, "limit": max(1, min(int(limit), 50))}
    headers = {
        "User-Agent": user_agent,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if config.get("key"):
        headers["Authorization"] = f"Bearer {config['key']}"
    response, attempts = _fetch_with_retry(
        "web",
        str(config.get("url") or ""),
        headers,
        transport=transport,
        timeout=timeout,
        retries=retries,
        max_retry_after=max_retry_after,
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )
    text = _decode_body(response.body)
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise SourceError(
            f"invalid JSON response from web search: {str(exc)[:120]}",
            code="invalid_response",
            attempts=attempts,
        ) from exc
    if isinstance(data, Mapping):
        items = data.get("results") or data.get("items") or data.get("data") or data.get("sources") or []
    elif isinstance(data, list):
        items = data
    else:
        items = []
    records: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        raw_authors = item.get("authors") or item.get("author") or []
        if isinstance(raw_authors, str):
            authors = [raw_authors]
        elif isinstance(raw_authors, Mapping):
            authors = [str(raw_authors.get("name") or "")]
        else:
            authors = [str(author.get("name") if isinstance(author, Mapping) else author) for author in raw_authors]
        record = _make_record(
            source="web",
            title=item.get("title") or item.get("name") or "",
            authors=[author for author in authors if author],
            year=item.get("year") or _year_from_date(item.get("published") or item.get("publishedAt") or item.get("date")),
            venue=item.get("venue") or item.get("site") or item.get("source") or "",
            url=item.get("url") or item.get("link") or item.get("href") or "",
            doi=item.get("doi") or "",
            abstract=item.get("snippet") or item.get("abstract") or item.get("content") or item.get("text") or "",
            type="webpage",
        )
        if record is not None:
            records.append(record)
    return records, attempts


def _search_source(
    source: str,
    plan: Mapping[str, Any],
    limit: int,
    *,
    timeout: float,
    transport: Callable[..., HttpResponse],
    user_agent: str,
    retries: int,
    max_retry_after: float,
    crossref_email: str,
    openalex_email: str,
    s2_api_key: str,
    web_config: Mapping[str, str] | None,
) -> tuple[list[dict[str, Any]], int]:
    if source == "arxiv":
        return _search_arxiv(
            plan, limit, timeout=timeout, transport=transport, user_agent=user_agent,
            retries=retries, max_retry_after=max_retry_after,
        )
    if source == "crossref":
        return _search_crossref(
            plan, limit, timeout=timeout, transport=transport, user_agent=user_agent,
            retries=retries, max_retry_after=max_retry_after, contact_email=crossref_email,
        )
    if source == "openalex":
        return _search_openalex(
            plan, limit, timeout=timeout, transport=transport, user_agent=user_agent,
            retries=retries, max_retry_after=max_retry_after, contact_email=openalex_email,
        )
    if source == "semantic_scholar":
        return _search_semantic_scholar(
            plan, limit, timeout=timeout, transport=transport, user_agent=user_agent,
            retries=retries, max_retry_after=max_retry_after, api_key=s2_api_key,
        )
    if source == "web":
        if not web_config:
            raise SourceError(
                "web search not configured (set PARTNER_WEB_SEARCH_URL)",
                code="web_not_configured",
                retryable=False,
            )
        return _search_web(
            plan, limit, timeout=timeout, transport=transport, user_agent=user_agent,
            retries=retries, max_retry_after=max_retry_after, config=web_config,
        )
    raise SourceError(f"unknown source: {source}", code="unknown_source", retryable=False)


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

_PROCESS_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_LOCK = threading.RLock()


def reset_cache() -> None:
    """Clear the in-process cache (tests / benchmark isolation)."""
    with _CACHE_LOCK:
        _PROCESS_CACHE.clear()


def _cache_path(workspace: str) -> Path:
    return Path(str(workspace)).expanduser() / "state" / "knowledge" / "external_search_cache.json"


def _cache_key(
    query: str,
    sources: Sequence[str],
    limit: int,
    year_from: int | None,
    year_to: int | None,
    workspace: str,
) -> str:
    workspace_key = ""
    if workspace:
        try:
            workspace_key = str(Path(str(workspace)).expanduser().resolve())
        except OSError:
            workspace_key = str(workspace)
    payload = json.dumps(
        {
            "query": _normalize_query(query),
            "sources": list(sources),
            "limit": int(limit),
            "year_from": year_from,
            "year_to": year_to,
            "workspace": workspace_key,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _read_disk_cache(workspace: str) -> dict[str, Any]:
    path = _cache_path(workspace)
    try:
        if not path.is_file() or path.stat().st_size > 8_000_000:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _trim_entries(entries: dict[str, dict[str, Any]], max_entries: int) -> dict[str, dict[str, Any]]:
    if len(entries) <= max_entries:
        return entries
    ordered = sorted(
        entries.items(),
        key=lambda item: float((item[1] or {}).get("cached_at") or 0.0),
        reverse=True,
    )
    return dict(ordered[: max(1, int(max_entries))])


def _cache_lookup(key: str, workspace: str) -> dict[str, Any] | None:
    with _CACHE_LOCK:
        entry = _PROCESS_CACHE.get(key)
    if isinstance(entry, dict):
        return entry
    if not workspace:
        return None
    data = _read_disk_cache(workspace)
    entries = data.get("entries") if isinstance(data.get("entries"), dict) else {}
    disk_entry = entries.get(key)
    if isinstance(disk_entry, dict):
        with _CACHE_LOCK:
            _PROCESS_CACHE[key] = disk_entry
        return disk_entry
    return None


def _cache_store(
    key: str,
    entry: dict[str, Any],
    *,
    workspace: str,
    max_entries: int,
) -> None:
    with _CACHE_LOCK:
        _PROCESS_CACHE[key] = entry
        trimmed = dict(_trim_entries(_PROCESS_CACHE, max_entries))
        _PROCESS_CACHE.clear()
        _PROCESS_CACHE.update(trimmed)
        if not workspace:
            return
        try:
            data = _read_disk_cache(workspace)
            entries = data.get("entries") if isinstance(data.get("entries"), dict) else {}
            entries = dict(entries)
            entries[key] = entry
            entries = _trim_entries(entries, max_entries)
            path = _cache_path(workspace)
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + f".{os.getpid()}.tmp")
            temp.write_text(
                json.dumps({"version": 1, "entries": entries}, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(temp, path)
        except (OSError, ValueError, TypeError) as exc:  # noqa: BLE001 - cache is best effort
            logger.debug("external_search disk cache write failed: %s", str(exc)[:160])


# ---------------------------------------------------------------------------
# Environment / user agent
# ---------------------------------------------------------------------------


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _resolve_float(value: Any, env_name: str, default: float, low: float, high: float) -> float:
    if value is None:
        number = _env_float(env_name, default)
    else:
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = default
    if number != number:  # NaN
        number = default
    return max(low, min(high, float(number)))


def _resolve_int(value: Any, env_name: str, default: int, low: int, high: int) -> int:
    if value is None:
        raw = os.environ.get(env_name, "").strip()
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _valid_email(value: Any) -> str:
    text = str(value or "").strip()
    return text if text and "@" in text and " " not in text else ""


def _research_email() -> str:
    """General research contact (``PARTNER_RESEARCH_EMAIL``), safe for any provider."""
    return _valid_email(os.environ.get("PARTNER_RESEARCH_EMAIL", ""))


def _crossref_contact() -> str:
    """Crossref polite-pool contact: ``CROSSREF_MAILTO`` then the general contact."""
    return _valid_email(os.environ.get("CROSSREF_MAILTO", "")) or _research_email()


def _openalex_contact() -> str:
    """OpenAlex polite-pool contact: ``OPENALEX_MAILTO`` then the general contact."""
    return _valid_email(os.environ.get("OPENALEX_MAILTO", "")) or _research_email()


def _contact_email() -> str:
    return _research_email()


def _s2_api_key() -> str:
    for name in ("S2_API_KEY", "SEMANTIC_SCHOLAR_API_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _web_search_config(
    web_search_url: str | None = None, web_search_key: str | None = None
) -> dict[str, str] | None:
    url = str(web_search_url if web_search_url is not None else os.environ.get("PARTNER_WEB_SEARCH_URL", "")).strip()
    key = str(web_search_key if web_search_key is not None else os.environ.get("PARTNER_WEB_SEARCH_KEY", "")).strip()
    if not url or not url.startswith(("http://", "https://")):
        return None
    return {"url": url, "key": key}


def default_user_agent() -> str:
    contact = _contact_email()
    base = f"PartnerResearch/1.0 (+{PROJECT_URL})"
    return f"{base}; mailto:{contact}" if contact else base


def _current_year() -> int:
    return datetime.fromtimestamp(_wall_clock(), tz=timezone.utc).year


def _iso_now() -> str:
    return datetime.fromtimestamp(_wall_clock(), tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Response helpers
# ---------------------------------------------------------------------------


def _receipt(
    provider: str,
    status: str,
    rows: int,
    kept: int,
    error: str,
    attempts: int,
    seconds: float,
) -> dict[str, Any]:
    return {
        "provider": provider,
        "status": status,
        "rows": int(rows),
        "kept": int(kept),
        "error": str(error or "")[:240],
        "attempts": int(attempts),
        "seconds": round(max(0.0, float(seconds)), 3),
    }


def _status_for_error(code: str) -> str:
    if code == "rate_limited":
        return STATUS_THROTTLED
    if code in ("timeout", "network_error", "transport_error"):
        return STATUS_UNAVAILABLE
    if code == "web_not_configured":
        return STATUS_UNCONFIGURED
    return STATUS_ERROR


def _cached_providers(sources: Sequence[str], results: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {source: 0 for source in sources}
    for record in results:
        for name in {str(record.get("source") or "")} | set(record.get("also_in") or []):
            if name in counts:
                counts[name] += 1
    return [
        _receipt(name, STATUS_CACHED, counts.get(name, 0), counts.get(name, 0), "", 0, 0.0)
        for name in sources
    ]


def _build_response(
    *,
    query: str,
    plan: Mapping[str, Any],
    results: list[dict[str, Any]],
    errors: Mapping[str, Any],
    providers: list[dict[str, Any]],
    cache: Mapping[str, Any],
    offline: bool,
    fallback: str,
    retrieved_at: str,
    started: float,
    partial: bool = False,
) -> dict[str, Any]:
    return {
        "ok": bool(results),
        "query": query,
        "normalized_query": str(plan.get("normalized_query") or ""),
        "query_plan": dict(plan),
        "sources": list(plan.get("sources") or []),
        "limit": int(plan.get("limit") or 0),
        "count": len(results),
        "results": results,
        "errors": dict(errors),
        "degraded": bool(errors) or bool(offline) or bool(fallback) or bool(partial),
        "offline": bool(offline),
        "fallback": fallback,
        "cache": dict(cache),
        "provider_receipts": providers,
        "retrieved_at": retrieved_at,
        "elapsed_seconds": round(max(0.0, _monotonic() - started), 3),
    }


def _normalize_sources(sources: Any) -> list[str]:
    if sources is None:
        return list(DEFAULT_SOURCES)
    if isinstance(sources, str):
        sources = [sources]
    out: list[str] = []
    for source in sources or []:
        name = str(source or "").strip().lower()
        if name and name not in out:
            out.append(name)
    return out


# ---------------------------------------------------------------------------
# Public search API
# ---------------------------------------------------------------------------


def search_external(
    query: Any,
    *,
    sources: Sequence[str] | str | None = None,
    limit: int | None = None,
    workspace: str = "",
    allow_network: bool = True,
    timeout: float | None = None,
    user_agent: str | None = None,
    retries: int | None = None,
    cache_ttl: float | None = None,
    cache_max_entries: int | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    transport: Callable[..., HttpResponse] | None = None,
    web_search_url: str | None = None,
    web_search_key: str | None = None,
    reference_year: int | None = None,
) -> dict[str, Any]:
    """Search external literature/material sources deterministically.

    Returns a JSON-serializable dict (see the module docstring).  Provider
    failures never raise: they appear in ``errors`` with a code and the
    response is marked ``degraded``.  ``allow_network=False`` is the offline
    mode and only reads the cache.
    """
    started = _monotonic()
    retrieved_at = _iso_now()
    raw_query = str(query if query is not None else "").strip()
    requested = _normalize_sources(sources)
    limit = _resolve_int(limit, "PARTNER_EXTERNAL_SEARCH_LIMIT", 10, 1, 50)
    timeout_s = _resolve_float(timeout, "PARTNER_EXTERNAL_SEARCH_TIMEOUT", DEFAULT_TIMEOUT, 1.0, 120.0)
    retries_n = _resolve_int(retries, "PARTNER_EXTERNAL_SEARCH_RETRIES", DEFAULT_RETRIES, 0, 5)
    ttl = _resolve_float(cache_ttl, "PARTNER_EXTERNAL_SEARCH_CACHE_TTL", DEFAULT_CACHE_TTL, 0.0, 365 * 86400.0)
    max_entries = _resolve_int(
        cache_max_entries,
        "PARTNER_EXTERNAL_SEARCH_CACHE_MAX_ENTRIES",
        DEFAULT_CACHE_MAX_ENTRIES,
        1,
        5000,
    )
    agent = str(user_agent or default_user_agent())
    reference = _norm_year(reference_year) or _current_year()
    http_transport = transport or _transport_hook or urllib_transport

    plan = build_query_plan(
        raw_query,
        sources=requested,
        limit=limit,
        year_from=year_from,
        year_to=year_to,
    )
    cache_info: dict[str, Any] = {
        "hit": False,
        "stale": False,
        "age_seconds": None,
        "path": str(_cache_path(workspace)) if workspace else "",
    }

    if not raw_query:
        error = {"code": "empty_query", "message": "query is empty", "status": 0, "attempts": 0, "retryable": False}
        return _build_response(
            query=raw_query, plan=plan, results=[], errors={"_query": error}, providers=[],
            cache=cache_info, offline=not allow_network, fallback="", retrieved_at=retrieved_at, started=started,
        )
    if not requested:
        error = {"code": "no_sources", "message": "no sources requested", "status": 0, "attempts": 0, "retryable": False}
        return _build_response(
            query=raw_query, plan=plan, results=[], errors={"_sources": error}, providers=[],
            cache=cache_info, offline=not allow_network, fallback="", retrieved_at=retrieved_at, started=started,
        )

    cache_key = _cache_key(raw_query, requested, limit, plan.get("year_from"), plan.get("year_to"), workspace)
    entry = _cache_lookup(cache_key, workspace)
    stale_entry: dict[str, Any] | None = None
    if entry is not None:
        age = max(0.0, _wall_clock() - float(entry.get("cached_at") or 0.0))
        if age <= ttl:
            cached_results = [dict(record) for record in entry.get("results") or [] if isinstance(record, Mapping)]
            cache_info.update({"hit": True, "stale": False, "age_seconds": round(age, 3)})
            return _build_response(
                query=raw_query, plan=plan, results=cached_results, errors={},
                providers=_cached_providers(requested, cached_results), cache=cache_info,
                offline=not allow_network, fallback="", retrieved_at=retrieved_at, started=started,
                partial=bool(entry.get("had_errors")),
            )
        stale_entry = entry

    if not allow_network:
        if stale_entry is not None:
            cached_results = [dict(record) for record in stale_entry.get("results") or [] if isinstance(record, Mapping)]
            age = max(0.0, _wall_clock() - float(stale_entry.get("cached_at") or 0.0))
            cache_info.update({"hit": True, "stale": True, "age_seconds": round(age, 3)})
            return _build_response(
                query=raw_query, plan=plan, results=cached_results, errors={},
                providers=_cached_providers(requested, cached_results), cache=cache_info,
                offline=True, fallback="stale_cache", retrieved_at=retrieved_at, started=started,
                partial=bool(stale_entry.get("had_errors")),
            )
        errors = {
            source: {
                "code": "offline_no_cache",
                "message": "network disabled and no cached results for this query",
                "status": 0,
                "attempts": 0,
                "retryable": False,
            }
            for source in requested
        }
        providers = [
            _receipt(source, STATUS_UNAVAILABLE, 0, 0, "offline and no cache", 0, 0.0) for source in requested
        ]
        return _build_response(
            query=raw_query, plan=plan, results=[], errors=errors, providers=providers,
            cache=cache_info, offline=True, fallback="", retrieved_at=retrieved_at, started=started,
        )

    s2_api_key = _s2_api_key()
    crossref_email = _crossref_contact()
    openalex_email = _openalex_contact()
    web_config = _web_search_config(web_search_url, web_search_key) if "web" in requested else None

    raw_records: list[dict[str, Any]] = []
    errors: dict[str, Any] = {}
    providers: list[dict[str, Any]] = []
    for source in requested:
        source_started = _monotonic()
        if source not in SUPPORTED_SOURCES:
            message = f"unknown source: {source}"
            errors[source] = {
                "code": "unknown_source",
                "message": message,
                "status": 0,
                "attempts": 0,
                "retryable": False,
            }
            providers.append(_receipt(source, STATUS_ERROR, 0, 0, message, 0, _monotonic() - source_started))
            continue
        if source == "web" and web_config is None:
            message = "web search not configured (set PARTNER_WEB_SEARCH_URL)"
            errors[source] = {
                "code": "web_not_configured",
                "message": message,
                "status": 0,
                "attempts": 0,
                "retryable": False,
            }
            providers.append(_receipt("web", STATUS_UNCONFIGURED, 0, 0, message, 0, _monotonic() - source_started))
            continue
        try:
            rows, attempts = _search_source(
                source,
                plan,
                limit,
                timeout=timeout_s,
                transport=http_transport,
                user_agent=agent,
                retries=retries_n,
                max_retry_after=MAX_RETRY_AFTER,
                crossref_email=crossref_email,
                openalex_email=openalex_email,
                s2_api_key=s2_api_key,
                web_config=web_config,
            )
        except SourceError as exc:
            errors[source] = exc.as_dict()
            providers.append(
                _receipt(source, _status_for_error(exc.code), 0, 0, exc.message, exc.attempts,
                         _monotonic() - source_started)
            )
            continue
        except Exception as exc:  # noqa: BLE001 - isolate adapters from each other
            message = f"{type(exc).__name__}: {str(exc)[:200]}"
            errors[source] = {
                "code": "adapter_error",
                "message": message,
                "status": 0,
                "attempts": 1,
                "retryable": False,
            }
            providers.append(
                _receipt(source, STATUS_ERROR, 0, 0, message, 1, _monotonic() - source_started)
            )
            continue
        rows = [row for row in rows if isinstance(row, Mapping)]
        raw_records.extend(dict(row) for row in rows)
        providers.append(
            _receipt(
                source,
                STATUS_READY if rows else STATUS_EMPTY,
                len(rows),
                0,
                "",
                attempts,
                _monotonic() - source_started,
            )
        )

    final = _finalize_results(raw_records, plan, limit, reference, retrieved_at)
    for receipt in providers:
        name = receipt["provider"]
        kept = sum(
            1 for record in final
            if record.get("source") == name or name in (record.get("also_in") or [])
        )
        receipt["kept"] = kept

    had_errors = bool(errors)
    if final:
        entry_payload = {
            "cached_at": _wall_clock(),
            "results": final,
            "query": raw_query,
            "sources": requested,
            "limit": limit,
            "had_errors": had_errors,
        }
        _cache_store(cache_key, entry_payload, workspace=workspace, max_entries=max_entries)
        return _build_response(
            query=raw_query, plan=plan, results=final, errors=errors, providers=providers,
            cache=cache_info, offline=False, fallback="", retrieved_at=retrieved_at, started=started,
        )

    if errors and stale_entry is not None:
        cached_results = [dict(record) for record in stale_entry.get("results") or [] if isinstance(record, Mapping)]
        if cached_results:
            age = max(0.0, _wall_clock() - float(stale_entry.get("cached_at") or 0.0))
            cache_info.update({"hit": True, "stale": True, "age_seconds": round(age, 3)})
            return _build_response(
                query=raw_query, plan=plan, results=cached_results, errors=errors,
                providers=_cached_providers(requested, cached_results), cache=cache_info,
                offline=False, fallback="stale_cache", retrieved_at=retrieved_at, started=started,
                partial=bool(stale_entry.get("had_errors")),
            )

    if not errors:
        entry_payload = {
            "cached_at": _wall_clock(),
            "results": [],
            "query": raw_query,
            "sources": requested,
            "limit": limit,
            "had_errors": False,
        }
        _cache_store(cache_key, entry_payload, workspace=workspace, max_entries=max_entries)
    return _build_response(
        query=raw_query, plan=plan, results=[], errors=errors, providers=providers,
        cache=cache_info, offline=False, fallback="", retrieved_at=retrieved_at, started=started,
    )


# ---------------------------------------------------------------------------
# Citation formatting
# ---------------------------------------------------------------------------


def _author_apa(name: str) -> str:
    name = _collapse(name)
    if not name:
        return ""
    if _CJK_RE.search(name) or "," not in name and len(name.split()) == 1:
        return name
    if "," in name:
        family, given = [part.strip() for part in name.split(",", 1)]
    else:
        parts = name.split()
        family, given = parts[-1], " ".join(parts[:-1])
    initials = " ".join(f"{part[0].upper()}." for part in given.split() if part and part[0].isalpha())
    return f"{family}, {initials}".strip().rstrip(",")


def _authors_apa(names: Sequence[str]) -> str:
    formatted = [_author_apa(name) for name in names if str(name).strip()]
    formatted = [name for name in formatted if name]
    if not formatted:
        return ""
    if len(formatted) == 1:
        return formatted[0]
    if len(formatted) <= 6:
        return ", ".join(formatted[:-1]) + ", & " + formatted[-1]
    return ", ".join(formatted[:6]) + ", et al."


def _authors_mla(names: Sequence[str]) -> str:
    formatted: list[str] = []
    clean = [str(name).strip() for name in names if str(name).strip()]
    for name in clean[:3]:
        if _CJK_RE.search(name):
            formatted.append(name)
            continue
        if "," in name:
            parts = [part.strip() for part in name.split(",", 1)]
            formatted.append(f"{parts[0]}, {parts[1]}" if parts[1] else parts[0])
            continue
        parts = name.split()
        if len(parts) == 1:
            formatted.append(parts[0])
        else:
            formatted.append(f"{parts[-1]}, {' '.join(parts[:-1])}")
    if not formatted:
        return ""
    if len(clean) == 1:
        return formatted[0]
    if len(clean) == 2:
        return f"{formatted[0]}, and {formatted[1]}"
    return f"{formatted[0]}, et al."


def format_citation(record: Mapping[str, Any], style: str = "apa") -> str:
    """Render one unified record as a simple APA / MLA / plain citation.

    Unknown styles fall back to APA.  Missing fields degrade gracefully; a
    record without authors renders as ``Anonymous`` and a missing year as
    ``n.d.``.
    """
    if not isinstance(record, Mapping):
        return ""
    style = str(style or "apa").lower()
    title = _clean_text(record.get("title")) or "Untitled"
    authors = [str(author).strip() for author in (record.get("authors") or []) if str(author).strip()]
    year = record.get("year")
    year_text = str(year) if year else "n.d."
    venue = _clean_text(record.get("venue"))
    link = str(record.get("url") or "").strip()
    doi = str(record.get("doi") or "").strip()
    if not link and doi:
        link = "https://doi.org/" + doi

    if style == "mla":
        author_text = _authors_mla(authors)
        title_part = f'"{_end_period(title)}"'
        venue_part = f"{venue}, {year_text}" if venue else year_text
        parts = [part for part in (author_text, title_part, _end_period(venue_part), link) if part]
        return " ".join(parts)
    if style == "plain":
        author_text = ", ".join(authors)
        head = f"{author_text} ({year_text})." if author_text else f"{year_text}."
        parts = [head, _end_period(title), _end_period(venue) if venue else "", link]
        return " ".join(part for part in parts if part).strip()
    author_text = _authors_apa(authors) or "Anonymous"
    parts = [f"{author_text} ({year_text}).", _end_period(title)]
    if venue:
        parts.append(_end_period(venue))
    if link:
        parts.append(link)
    return " ".join(part for part in parts if part).strip()


def format_results(
    payload_or_records: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    *,
    style: str = "apa",
    max_items: int = 10,
    include_abstract: bool = False,
) -> str:
    """Numbered citation list for a search response or a record sequence.

    Returns an empty string for no results (like the legacy formatter), so
    callers can append an explicit "no results" message themselves.
    """
    if isinstance(payload_or_records, Mapping):
        records = payload_or_records.get("results") or []
    elif isinstance(payload_or_records, (list, tuple)):
        records = payload_or_records
    else:
        records = []
    try:
        limit = max(1, int(max_items))
    except (TypeError, ValueError):
        limit = 10
    lines: list[str] = []
    for index, record in enumerate([row for row in records if isinstance(row, Mapping)][:limit], 1):
        lines.append(f"{index}. {format_citation(record, style=style)}")
        if include_abstract and record.get("abstract"):
            lines.append(f"   {str(record.get('abstract'))[:300]}")
    return "\n".join(lines)


def search_and_record(
    query: Any,
    *,
    workspace: str,
    sources: Sequence[str] | str | None = None,
    limit: int | None = None,
    **search_kwargs: Any,
) -> dict[str, Any]:
    """``search_external`` plus recording top results into the dialogue Recorder.

    Recording happens only when ``workspace`` is non-empty and results exist;
    failures are non-fatal.  The Recorder adapter lives in
    :mod:`partner.knowledge.searcher` (its single legacy ``dialogue`` importer),
    so this module does not add a second direct dependency on that package.
    Nothing is written under ``docs/rsi`` or ``docs/rsi/knowledge`` and no
    separate evidence file is produced.
    """
    response = search_external(
        query, sources=sources, limit=limit, workspace=workspace, **search_kwargs
    )
    if workspace and response.get("results"):
        try:
            from . import searcher

            searcher._record_knowledge(
                workspace, str(query or "external_search"), response["results"][:5],
                "external_search",
            )
        except Exception as exc:  # noqa: BLE001 - recording is best effort
            logger.debug("external_search record failed: %s", str(exc)[:160])
    return response


__all__ = [
    "DEFAULT_SOURCES",
    "HttpResponse",
    "RateLimiter",
    "SUPPORTED_SOURCES",
    "SourceError",
    "build_query_plan",
    "default_user_agent",
    "format_citation",
    "format_results",
    "reset_cache",
    "reset_rate_limits",
    "score_record",
    "search_and_record",
    "search_external",
    "urllib_transport",
]


# ---------------------------------------------------------------------------
# CLI (manual end-to-end check)
# ---------------------------------------------------------------------------


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Partner external literature search")
    parser.add_argument("query", help="free-text topic or research question")
    parser.add_argument("--sources", default="", help="comma-separated sources (default: scholarly four)")
    parser.add_argument("--limit", type=int, default=10, help="max results (1-50)")
    parser.add_argument("--workspace", default="", help="workspace root for the disk cache")
    parser.add_argument("--offline", action="store_true", help="cache-only, no network")
    parser.add_argument("--format", choices=("json", "apa", "mla", "plain"), default="json")
    parser.add_argument("--timeout", type=float, default=None, help="socket timeout seconds")
    parser.add_argument("--year-from", type=int, default=None)
    parser.add_argument("--year-to", type=int, default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)
    sources = tuple(part.strip() for part in args.sources.split(",") if part.strip()) or None
    response = search_external(
        args.query,
        sources=sources,
        limit=args.limit,
        workspace=args.workspace,
        allow_network=not args.offline,
        timeout=args.timeout,
        year_from=args.year_from,
        year_to=args.year_to,
    )
    if args.format == "json":
        print(json.dumps(response, ensure_ascii=False, indent=2))
    else:
        text = format_results(response, style=args.format, max_items=args.limit)
        if text:
            print(text)
        else:
            print(
                "no results; errors="
                + json.dumps(response.get("errors") or {}, ensure_ascii=False),
                file=sys.stderr,
            )
    return 0 if response.get("results") else 1


if __name__ == "__main__":
    raise SystemExit(_main())
