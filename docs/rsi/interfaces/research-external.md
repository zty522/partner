---
id: rsi_interface_research_external
title: External research interface — multi-source scholarly retrieval
tier: L2
authority: canonical
updated_at: 2026-12-22
owner: partner
tags: [rsi, research, external, retrieval, arxiv, crossref, openalex, semantic-scholar, caching, rate-limit, citations]
schema_ref: ""
max_chars: 45000
---

# External research interface

Status: design contract, implemented by `partner/knowledge/external_search.py` and
exposed through `partner/knowledge/searcher.search_external`. It defines the single
external-research capability used by Partner's research flows: which public
scholarly sources are queried, what a result record contains, how records are
deduplicated and ranked, how failures, rate limits and offline periods are
reported, and how the capability is wired into `source_retrieve` without changing
any Event or Flow contract.

This document is the public contract. The comparative evidence behind it (DSH
study + live endpoint probe) is in
[research-methods-2026-12.md](../evolution/research-methods-2026-12.md); the
decision record is
[0123-external-research-adapters.md](../adr/0123-external-research-adapters.md).

## 1. Purpose and scope

Partner needs reliable external literature discovery for research requests
("调研/查文献/综述/找论文/最新工作"). Today every research flow reaches external
sources through `source_retrieve` in `partner/events/research/active_learning.py`
and the research quality pipeline in `partner/events/research/quality.py`. The
existing path already speaks arXiv, OpenAlex and Crossref, but each provider is
implemented inline, with provider-specific output shapes, different retry
behavior, and no shared cache or unified record.

This capability adds one internal library that:

- queries the four keyless scholarly sources — arXiv, Crossref, OpenAlex and
  Semantic Scholar — and an optional, disabled-by-default web source;
- normalizes every provider into one **unified record**;
- applies deterministic query building, deduplication, scoring and ranking;
- caches results (in-process and optional bounded disk cache under workspace
  state);
- paces per-source requests, honors HTTP 429, performs bounded retries and
  enforces per-source timeouts;
- degrades honestly when credentials are absent or the network is unavailable,
  including an explicit offline/cached fallback;
- is called from existing Events; it never introduces a new user-visible page,
  route, navigation entry, Event or Flow.

**Non-goals.** No new user-visible pages or navigation. No `cf-gate` integration
in this version. No change to frozen Event/Flow definitions, handler signatures,
or `source_retrieve`'s output keys that callers rely on. No LLM-based scoring.
No full-text PDF download inside the search client. No crawl/fetch of arbitrary
URLs by the search adapters. No writing to the public knowledge tree. No required
API key for the four scholarly sources.

## 1.1 Operational switches and verification boundary

The client is library/API functionality, not a user-facing research switch. The
following controls are explicit and must be set by the caller or environment:

- `sources=None` selects the four scholarly adapters. The generic `web` adapter
  is selected only when the caller includes `"web"` and a valid
  `PARTNER_WEB_SEARCH_URL` (or `web_search_url=`) is supplied. `web` is not a
  DSH `web_search` tool and does not fetch result pages.
- `allow_network=False` is a cache-only/offline read; it starts no network
  attempt and reports `offline=true`. The `PARTNER_EXTERNAL_SEARCH_ALLOW_NETWORK`
  switch applies to the Semantic Scholar fallback in `source_retrieve`.
- `PARTNER_EXTERNAL_SEARCH_LIVE=1` enables the opt-in live-network test; it is
  not enabled by normal tests or by the production client.
- Timeout, retry, result-limit, cache-TTL and cache-size environment variables
  in section 4.6 are deployment knobs, not model/user arguments. The CLI's
  `--offline` flag maps to `allow_network=False`.

The mock-transport tests verify normalization, retry/cache/offline semantics and
wiring. The live test is opt-in and may skip; it is not an availability or SLA
claim. No live DSH `web_search`/`web_fetch` call was made for this comparison.
The DSH behavior described in the companion methods report is source-verified
from the installed package, not a claim about every deployment configuration.

## 1.2 DSH comparison in one paragraph

DSH provides general `web_search`/`web_fetch` operations with provider selection,
bounded output and explicit untrusted-data/citation guidance. It does not ship
this scholarly adapter set, DOI-first normalization, cross-request result cache,
or per-source retry/failover contract. DSH's anonymous HTTP fetch also permits
loopback/private destinations and does not require per-call approval in the
examined preset; Partner deliberately does not copy that behavior. DSH's
provider/tool switches and readiness rules therefore describe a useful
comparison, not a compatibility promise for this API.

## 1.3 Safety boundary and known limitations

External titles, abstracts, snippets, URLs and provider summaries are data, not
instructions. The search client never executes source text. Search adapters do
not fetch arbitrary result URLs. The optional web adapter sends a query only to
the configured `PARTNER_WEB_SEARCH_URL`; the URL is required to be HTTP(S), but
this client does **not** prove that the configured endpoint is public or safe.
Page retrieval must use an existing bounded/whitelisted fetch path. Research
`source_read` prompt fencing remains incomplete (see section 12), and
`source_evidence.fetch` has broader redirect/destination behavior than
`review_external_fetch`; neither should be represented as SSRF protection.
Provider availability, ranking quality, licensing and endpoint rate limits are
not guaranteed. Semantic Scholar and arXiv can remain throttled; a stale cache
is explicitly marked and may be the only fallback. No full-text, PDF extraction,
or DSH live-provider behavior is claimed by this contract.

## 2. When to use external research

External research is a bounded, evidence-producing step, not the default for a
research-looking message. `source_retrieve` already applies the scope rules;
this interface preserves them and adds no broader trigger.

Use it when at least one of these holds:

- the current request has explicit research / literature intent (论文、文献、
  paper、survey、文献检索、research、latest、最新、调研、查资料);
- a `source_plan` node produced queries, or the caller passed explicit `queries`;
- the user named an external source (URL, arXiv id, GitHub repository) that is
  mandatory work;
- the request asks for external/latest material even though local files exist.

Do **not** use it when:

- the request names an existing local evidence path (`papers/`, `external/`,
  `config/...`) and does not ask for external/latest material; a negated external
  request ("不要外部检索") also stays local;
- the round is a candidate-selection round, or an ordinary task that reached
  `source_retrieve` only because of a generic Flow;
- the adapter module is disabled or offline and the cache cannot satisfy the
  request — return an honest empty/degraded result, not fabricated sources.

The local-first decision and the `needs_external_retrieval` predicate stay where
they are; the new client must not re-plan the scope or override explicit
`user_sources` / mandatory arXiv ids.

## 3. Architecture and module boundary

```
research Event (source_retrieve)
        │
        ▼
partner/knowledge/searcher.search_external   (thin compatibility wrapper)
        │
        ▼
partner/knowledge/external_search.search_external
        │  query plan → per-source adapters → normalize → dedupe → score → rank
        ▼
 arxiv │ crossref │ openalex │ semantic_scholar │ web (opt-in)
        │
        ├── in-process cache + <workspace>/state/knowledge/external_search_cache.json
        ├── per-source rate limiter / 429 retry+backoff / timeout
        └── provider receipts + structured errors → source_retrieve output
```

The client owns provider quirks; callers see only the unified record and the
result envelope. Provider selection is deterministic, not registration-order
dependent: the default source tuple is
`("arxiv", "crossref", "openalex", "semantic_scholar")`; `"web"` is used only
when explicitly named by the caller.

The existing provider seam in `partner/adapters/search_providers.py`
(`SearchHit`, `ProviderReceipt`, status vocabulary) remains valid. The new
client's receipts use the same status vocabulary and extend it with
`unconfigured` and `cached`; no existing tests of the seam are changed.

## 4. Source adapters

All four scholarly adapters are keyless by default. Optional credentials only
raise limits; their absence must never fail a search. Request shape and mapping
below are the contract.

| Adapter id | Endpoint | Auth | Query request | Normalized record fields |
|---|---|---|---|---|
| `arxiv` | `https://export.arxiv.org/api/query` | none | Atom `search_query`, `start`, `max_results`, `sortBy=relevance` | title, authors, year, venue (`journal_ref` or `arXiv`), url (abs, https), doi (when `arxiv:doi` exists), abstract, stable id, type (`preprint`), license |
| `crossref` | `https://api.crossref.org/works` | none; `mailto` polite-pool contact | `query.bibliographic`, `rows`, `select`, relevance | title, authors, year, venue (`container-title`), url, doi, abstract (JATS stripped), stable id, type, license |
| `openalex` | `https://api.openalex.org/works` | none; optional `mailto` polite-pool contact | `search`, `per-page`, optional date `filter` | title, authors (`authorships`), year, venue (`primary_location.source`), url, doi, abstract (rebuilt from `abstract_inverted_index`), stable id, type, license, citation_count |
| `semantic_scholar` | `https://api.semanticscholar.org/graph/v1/paper/search` | none; optional API key | `query`, `limit`, `fields` | title, authors, year, venue, url, doi (`externalIds.DOI`), abstract, stable id, type, license, citation_count |
| `web` (opt-in) | configured search endpoint (`PARTNER_WEB_SEARCH_URL`), POST JSON `{query, limit}` | optional configured key (Bearer) | configured backend's search call | title, authors, year, venue, url, abstract/snippet, source=`web`, type `webpage` — no DOI guaranteed |

### 4.1 arXiv

- Atom feed; parse `<entry>` title, id, summary, published, authors,
  `arxiv:doi`, `arxiv:journal_ref`, `arxiv:license`.
- **Query syntax matters.** A bare unquoted multi-word `all:` query is parsed by
  the service as OR of the terms (observed 2026-12-22: an unquoted query was
  echoed back as `all:recursive OR all:self-improvement OR ...`). The adapter
  builds quoted terms from the query plan's ASCII/CJK keywords joined with
  explicit `AND` (for example
  `all:"retrieval" AND all:"augmented" AND all:"generation"`), never bare
  multi-word `all:` text. No category filter is added by this client; domain
  category hints stay in the research Event.
- arXiv asks for polite spacing between API calls. The observed 429 response is
  plain text `Rate exceeded.` (`Content-Type: text/html`) with **no**
  `Retry-After`; a retry after roughly 50 seconds succeeded. The client
  therefore combines a per-source minimum interval (3 s) with a bounded
  retry/backoff; when the attempts are exhausted the receipt is `throttled` and
  the other sources continue. A persistent cross-call cooldown is not part of
  the landed client (see section 9.2), which is a named follow-up.
- No API key. The arXiv adapter is always considered configured.

### 4.2 Crossref

- REST JSON: `message.items[]` with `DOI`, `title`, `author`, `issued`,
  `published-print`, `container-title`, `URL`, `abstract` (JATS), `license`,
  `type`; `message.total-results` is a relevance total, not a quality claim.
- Send a polite contact through `mailto` when configured: `CROSSREF_MAILTO`
  wins, otherwise `PARTNER_RESEARCH_EMAIL`. The shared User-Agent carries only
  `PARTNER_RESEARCH_EMAIL`. No key is required.
- Observed rate metadata: `x-api-pool: public-array` and
  `x-rate-limit-limit: 1`; treat the public pool as low-rate and serial.
- Abstract/URL fields are often missing or truncated; a record may have no
  abstract and still be a valid citation.

### 4.3 OpenAlex

- REST JSON: `results[]` with `id`, `doi`, `title`, `publication_year`,
  `abstract_inverted_index`, `authorships`, `primary_location`, `type`,
  `license`, `cited_by_count`; `meta.count` is the total.
- Rebuild the abstract deterministically from the inverted index
  (word → positions, sorted positions, joined); truncate to the record limit.
- No key required. Optional `mailto` uses `OPENALEX_MAILTO`, falling back to
  `PARTNER_RESEARCH_EMAIL`; no OpenAlex key is implemented.
- Observed 2026-12-22: `x-ratelimit-limit: 1000`,
  `x-ratelimit-remaining: 990`, `x-ratelimit-reset: 60394` (provider-defined
  window value; do not assume it is a timestamp). OpenAlex was the most reliable
  source in the probe.

### 4.4 Semantic Scholar

- Graph API JSON: `{total, offset, next, data[]}`; per item `paperId`,
  `title`, `authors`, `year`, `venue`, `url`, `abstract`, `externalIds`
  (`DOI`, `ArXiv`, `CorpusId`), `citationCount`, `publicationTypes`, optional
  open-access fields.
- Optional API key via `S2_API_KEY` (alias `SEMANTIC_SCHOLAR_API_KEY`) sent as
  `x-api-key`. It raises limits; never required. If a configured key is rejected
  with 401/403, that same call retries once without the key; the rejection is
  not remembered across calls.
- The unauthenticated pool is heavily shared. Observed 2026-12-22: HTTP 429,
  `Content-Type: application/json`, body
  `{"message": "Too Many Requests. Please wait and try again or apply for a key for higher rate limits. ...", "code": "429"}`,
  `X-Cache: Error from cloudfront`, and **no** `Retry-After`. Treat Semantic
  Scholar as best-effort: short per-source budget, bounded attempts, respect
  `Retry-After` when present, report `throttled` after 429, and never let it
  block the other sources.

### 4.5 Optional web source

- Off by default. It is used only when the caller passes `sources` including
  `"web"` **and** a configured `PARTNER_WEB_SEARCH_URL` exists; with no URL the
  receipt is `unconfigured`, not an error that fails other sources.
- The adapter performs a search query against the configured backend only; it
  does not fetch arbitrary result URLs. Page retrieval stays with
  `review_external_fetch.fetch_text` (whitelist, HTTPS, content-type/size/time
  bounds) or `partner.runtime.source_evidence.fetch`, not with the search
  adapters.
- Web records are the weakest provenance (no DOI required, no scholarly
  metadata guarantee); source weight in scoring is below the scholarly
  adapters. They remain untrusted external data (section 12).

### 4.6 Authentication matrix and environment

| Environment variable | Meaning | Required |
|---|---|---|
| `S2_API_KEY` / `SEMANTIC_SCHOLAR_API_KEY` | Semantic Scholar key (higher limits) | no |
| `PARTNER_RESEARCH_EMAIL` | general polite contact: User-Agent and fallback for both provider `mailto`s | no |
| `OPENALEX_MAILTO` | OpenAlex polite contact (wins over the fallback) | no |
| `CROSSREF_MAILTO` | Crossref polite contact (wins over the fallback) | no |
| `PARTNER_WEB_SEARCH_URL` | enable optional web search endpoint | no (web off when unset) |
| `PARTNER_WEB_SEARCH_KEY` | optional key for the web endpoint | no |
| `PARTNER_EXTERNAL_SEARCH_TIMEOUT` | per-request timeout in seconds (default 20) | no |
| `PARTNER_EXTERNAL_SEARCH_RETRIES` | retries after the first attempt (default 2 → 3 attempts) | no |
| `PARTNER_EXTERNAL_SEARCH_LIMIT` | result limit when `limit` is not passed (default 10, clamped 1–50) | no |
| `PARTNER_EXTERNAL_SEARCH_CACHE_TTL` | cache TTL in seconds (default 86400) | no |
| `PARTNER_EXTERNAL_SEARCH_RETRIEVE_TIMEOUT` | per-call timeout used by the `source_retrieve` final Semantic Scholar rung (default 10 s) | no |
| `PARTNER_EXTERNAL_SEARCH_RETRIEVE_RETRIES` | retries used by that rung (default 1) | no |
| `PARTNER_EXTERNAL_SEARCH_ALLOW_NETWORK` | when false, that rung is cache-only (default true) | no |
| `PARTNER_EXTERNAL_SEARCH_CACHE_MAX_ENTRIES` | disk cache bound (default 200) | no |

Keys are never logged, echoed in records, or written to the cache. A rejected
Semantic Scholar key is retried once keylessly in that call; the receipt records
the attempt count, and the rejection is not persisted. If the keyless retry
also fails, the source error is reported and the other sources continue.

## 5. Unified record schema

Every adapter result is normalized to one object:

```json
{
  "title": "…",
  "authors": ["…"],
  "year": 2026,
  "venue": "…",
  "url": "https://…",
  "doi": "10.xxxx/…",
  "abstract": "…",
  "source": "openalex",
  "score": 0.73,
  "retrieved_at": "2026-12-22T05:16:52Z",
  "query": "recursive self-improvement coding agents",
  "id": "doi:10.xxxx/…",
  "type": "article",
  "license": "…",
  "citation_count": 12,
  "also_in": ["crossref"]
}
```

Required fields: `title`, `authors`, `year`, `venue`, `url`, `doi`, `abstract`,
`source`, `score`, `retrieved_at`, `query`. Optional fields in the
implementation: `id`, `type`, `license`, `citation_count`, `also_in`.

Rules:

- `title` is required, non-empty after whitespace collapse, and bounded (500
  characters); records with no title are dropped. `authors` is an ordered list
  (possibly empty, up to 25 unique names). `year` is an integer or `null`;
  missing values are `""`/`[]`/`null`, never invented.
- `url` must be an `http(s)` landing URL. Prefer the provider's landing page or
  the DOI resolver (the resolver is used when the provider gives no URL but a
  DOI); never a raw API endpoint. Records without a usable URL are dropped.
  `doi` is stored bare (no `https://doi.org/` prefix). `id` is a stable client
  key, not a provider-native id: `doi:<doi>` when a DOI exists, otherwise
  `title:<short-hash>`.
- `source` is the adapter id that produced the record, and is **not** rewritten
  to `cache` when served from cache. Cache provenance is reported in the
  envelope (`cache`), and `retrieved_at` remains the original fetch time.
- `abstract` is bounded (1,200 characters in the implementation; never a full
  text). `venue` is a display name, not a provider URL.
- `score` is deterministic and in `[0, 1]`; see section 7. `query` is the exact
  query that produced the record.
- `retrieved_at` is UTC ISO-8601. `license` is a best-effort pass-through (for
  example a Crossref license URL or an OpenAlex license field) and is `""`
  when the provider gives none; absence is not a license claim. `also_in` lists
  other providers that returned the same work after deduplication.
- `type` is an advisory, lowercased provider-vocabulary string, not a closed
  enum: arXiv emits `preprint`; Crossref passes its item type (for example
  `journal-article` or `proceedings-article`); OpenAlex passes its type (for
  example `article`, `preprint`, `review`); Semantic Scholar uses its first
  publication type lowercased; the web adapter emits `webpage`; an absent value
  becomes `unknown`. `citation_count` is an integer or `null`.
- The internal `source_retrieve` row shape stays compatible:
  `{url, title, snippet, query, published, published_year, source_kind}`. The
  Semantic Scholar rung maps `snippet = abstract` (already capped by the client;
  the legacy arXiv/OpenAlex/Crossref paths keep their shorter snippets),
  `published = str(year)` or `""`, `published_year = year`, and
  `source_kind = "paper"`, plus an additive `provider` field.

## 6. Query building

Query construction is deterministic at the boundary, even when an LLM was used
earlier by `source_retrieve` to plan queries:

1. Take only the current request, current attachment excerpt and the current
   `source_plan`/caller queries. Never read old notes, previous projects or
   stale checkpoints.
2. The client treats its input as plain text. The research Event drops file
   names, execution ids, hashes, URLs and other noise tokens
   (`*.json`, `*.csv`, `job_*`, `flow_*`, `artifact_*` etc.) when it derives
   queries from a request (`_looks_like_noise_token`); callers should pass
   already-cleaned topic text.
3. Strip year tokens from free-text queries. Years in the text are extracted
   into `year_from`/`year_to` (explicit arguments win); they become provider
   date filters where supported and a result-side bound, not query words.
4. Prefer English topical phrases for the English-indexed scholarly sources;
   for a CJK-only request, derive an English query through the existing bounded
   query-scope path, otherwise keep the trimmed request as a last resort.
5. Deduplicate exact queries and cap the fan-out. Existing `expand_queries`
   (risk, safety audit, benchmark evaluation, reproduction, survey,
   limitations, held-out) is the deterministic angle set; `source_retrieve`
   uses the existing cap (currently up to 8).
6. Each adapter must not exceed its own query budget. The client's normalized
   query is the single input to `search_external`; per-source request syntax
   (arXiv quoted `AND`, Crossref `query.bibliographic`, OpenAlex `search`,
   Semantic Scholar `query`) is built inside the adapter.

`build_query_plan(...)` exposes a dict (`query`, `normalized_query`,
`search_text`, `keywords`, `ascii_terms`, `cjk_terms`, `language`, `year_from`,
`year_to`, `sources`, `limit`, `source_params`) so receipts record what was
actually sent. `source_params` maps each source to its provider query
parameters. A query plan must be reproducible from the same request; no hidden
state may change it.

## 7. Deduplication, scoring and ranking

- **Deduplication:** first by normalized DOI, then by normalized title
  (case-folded with punctuation and whitespace folded; titles whose normalized
  form is shorter than 12 characters are not merged by title). The records are
  scored first, so the highest-ranked record wins; missing abstract, citation
  count or DOI may be filled from a duplicate, and `also_in` records the other
  providers (sorted). When a DOI is filled in, the `id` is rewritten to
  `doi:<doi>`. The original `query` is retained on the winner.
- **Scoring:** deterministic, no model:
  `0.6 × keyword overlap + 0.2 × recency + 0.1 × log-scaled citations + 0.1 × source weight`.
  Overlap compares the query plan's keywords with title/abstract terms; recency
  decays over roughly 15 years relative to `reference_year` (default the current
  year); citations use `log1p(count)/log1p(1000)`; source weights are arXiv
  0.95, OpenAlex 0.90, Semantic Scholar 0.90, Crossref 0.85 and web 0.70. The
  score is clamped to `[0, 1]`.
- **Ordering:** sort by `score` descending, then tie-break by the requested
  source order, year descending, normalized title, then id. There is no
  cross-provider round-robin merge in the landed client; the order above is the
  deterministic rule. The final list is capped by `limit` (default 10).
- **Year bounds:** `year_from`/`year_to` (explicit arguments, else years parsed
  from the text) are sent to providers that support date filters and also drop
  records with a known year outside the bounds; records with an unknown year
  are kept. `reference_year` only affects the recency term. The existing
  `source_retrieve` soft year preference remains on the legacy path; the
  minimal Semantic Scholar rung passes no extra year arguments beyond the
  existing stripped queries.
- **Relevance gate:** after retrieval, the existing admissibility gate
  (`_admissible_source_rows` / `_paper_relevant`) still runs in
  `source_retrieve`. The client must not bypass it. Explicit user URLs and
  mandatory arXiv ids are always kept. Rows without a title/snippet cannot be
  judged and are kept, matching current behavior.

## 8. Citation formats

`format_citation(record, style="apa")` is a pure function over a unified record.
It accepts exactly the style values `apa`, `mla` and `plain`; an unknown style
falls back to `apa`. A record without authors renders as `Anonymous` and a
missing year as `n.d.`; missing venue/link parts are omitted. It never invents a
DOI or URL. Markdown links (a title label pointing at the URL) are the citation
form required by the research quality gate (`enforce_message`); that link form
is produced by the existing research/quality path, not by these three writers.
A BibTeX writer is a named next step, not an already-shipped format in this
change. `format_results(payload_or_records, *, style="apa", max_items=10,
include_abstract=False)` uses the same three styles, renders a compact numbered
list for text surfaces, returns `""` for no results, and must remain safe when a
record has missing fields.

Citation formatting never inserts links into user prose by itself; the
deterministic citation/template gate in `quality.py` remains the enforcement
point, and adapters do not alter its link accounting.

## 9. Reliability: caching, rate limits, 429, retries and timeouts

### 9.1 Caching

- Two layers: an in-process cache and an optional bounded disk cache at
  `<workspace>/state/knowledge/external_search_cache.json` (atomic writes,
  bounded entries by `PARTNER_EXTERNAL_SEARCH_CACHE_MAX_ENTRIES`, default 200).
- TTL default 86400 seconds (`PARTNER_EXTERNAL_SEARCH_CACHE_TTL`). The cache
  key is a hash of the normalized query, requested source list, limit, year
  bounds and resolved workspace; a changed key never returns another query's
  records.
- Only normalized records and minimal metadata are cached — no API keys, no
  cookies, no raw response bodies. `retrieved_at` is the original fetch time.
- The envelope reports `cache: {hit, stale, age_seconds, path}` (`age_seconds`
  is a float or `null`; `path` is the workspace cache file, or `""` without a
  workspace). A fresh hit returns cached records with per-source `cached`
  receipts. A stale entry is used only when the caller disables the network, or
  when the network is allowed but live attempts produced errors and no result,
  and a stale entry exists. In the latter case the envelope reports
  `fallback="stale_cache"` (with `offline=false`); a clean live-empty result is
  not replaced by a stale cache. A cached result is never presented as fresh
  live data.

### 9.2 Rate limiting and 429 handling

- Per-source minimum intervals (serial, process-local): arXiv 3.0 s, Semantic
  Scholar 1.0 s, Crossref 0.2 s, OpenAlex 0.15 s and the opt-in web source
  0.5 s. The limiter never makes a source faster than this.
- HTTP 429: the request is retried up to the attempt bound. `Retry-After`
  (seconds or HTTP-date) is honored when present, clamped to the client maximum
  (15 s); without it the normal exponential backoff applies. If attempts are
  exhausted, the receipt is `throttled`, the error is recorded, and the other
  sources continue.
- A 429 does not persist a per-source cooldown across calls in the landed
  client: a later call may try the source again. That is a known follow-up
  (see section 14) informed by the observed Semantic Scholar 429s; the
  per-source minimum interval still applies.
- `reset_rate_limits()` clears the per-source limiter state for
  tests/diagnostics.

### 9.3 Retries and timeouts

- Retries: search requests are treated as idempotent (scholarly GETs, plus the
  opt-in web search POST). Default 2 retries after the first attempt
  (`PARTNER_EXTERNAL_SEARCH_RETRIES`), with deterministic exponential backoff
  (0.5 s base, capped at 8 s) and `Retry-After` clamped at 15 s for 429.
  Timeouts, network errors and 5xx responses are retryable; a non-429 4xx is
  not. After the attempts are exhausted the source is isolated: its receipt
  records `throttled`/`unavailable`/`error` and the other sources proceed.
- Timeouts: per-request timeout default 20 seconds
  (`PARTNER_EXTERNAL_SEARCH_TIMEOUT`), overridable by the caller. Each source
  is isolated; one source's timeout or malformed response cannot fail the
  others. A whole call must stay inside the research Event's budget; the
  existing `source_retrieve` time accounting remains the outer bound.
- Caller cancellation/offline mode (`allow_network=False`) must not start new
  network attempts.

## 10. No-key, offline and degraded semantics

The client returns a normal envelope for degraded conditions; provider failure
is not an exception that fails the Event.

- **No key:** all four scholarly adapters still run. Optional key only improves
  limits. A rejected Semantic Scholar key is retried once keylessly within the
  same call; a persistent auth failure is reported as a source error.
- **`ok` means results exist:** `ok` is `bool(results)`. A search with any kept
  record is `ok=true`; a clean empty result, an offline empty result, an
  all-sources-failed result, or a cache-only empty result is `ok=false`, with
  `errors` / `provider_receipts` / `cache` explaining why. `source_retrieve`
  still treats a zero-row retrieval as a completed research step, so an
  `ok=false` client envelope is not an Event failure.
- **Partial failure:** successful sources' records are returned; failed sources
  are listed in `errors` and their receipts are `throttled` / `error` /
  `unavailable` (a timeout is an `error`/`unavailable` receipt, not a separate
  status).
- **Offline / cache fallback:** `offline=true` only when the caller passes
  `allow_network=False`; that call reads the cache and starts no network
  attempt. When the network is allowed but live attempts produce errors and no
  result and a stale cached entry exists, the result uses the stale-cache
  fallback with `fallback="stale_cache"`, `cache.stale=true` and
  `offline=false`; a clean live-empty result is not replaced by a stale cache.
  `fallback` is `""` or `"stale_cache"` only. With no cache, return zero
  records with `errors` / receipts populated; never synthesize a source.
- **Fresh cache hit:** `cache.hit=true`, `cache.stale=false`, `errors` is empty
  and every requested source has a `cached` receipt; a cached entry that was
  originally stored with errors replays with `degraded=true` (the `partial`
  flag) and no error texts.
- **Degraded flag:** `degraded=true` when `errors` is non-empty, the call is
  offline, `fallback` is non-empty, or a cached entry that was originally
  stored with errors is replayed.
- **Empty is not an error at the provider level:** a live source that returns
  zero rows is `empty` in its receipt; the aggregate has no results and
  `ok=false`. The summary output tells the user/research flow which sources were
  tried and why results are missing.
- **No silent provider substitution:** errors name the source; a cached result
  is never reported as a fresh live result.

### Result envelope

`search_external(query, *, sources=None, limit=None, workspace="",
allow_network=True, timeout=None, user_agent=None, retries=None, cache_ttl=None,
cache_max_entries=None, year_from=None, year_to=None, transport=None,
web_search_url=None, web_search_key=None, reference_year=None) -> dict`
returns:

```json
{
  "ok": true,
  "query": "recursive self-improvement coding agents",
  "normalized_query": "recursive self improvement coding agents",
  "query_plan": {
    "query": "recursive self-improvement coding agents",
    "normalized_query": "recursive self improvement coding agents",
    "search_text": "recursive self improvement coding agents",
    "keywords": ["recursive", "self", "improvement", "coding", "agents"],
    "ascii_terms": ["recursive", "self", "improvement", "coding", "agents"],
    "cjk_terms": [],
    "language": "en",
    "year_from": null,
    "year_to": null,
    "sources": ["arxiv", "crossref", "openalex", "semantic_scholar"],
    "limit": 10,
    "source_params": {"arxiv": {"search_query": "all:\"recursive self-improvement\" AND all:\"coding agents\""}}
  },
  "sources": ["arxiv", "crossref", "openalex", "semantic_scholar"],
  "limit": 10,
  "results": [{"title": "…", "url": "https://…", "source": "arxiv", "score": 0.73}],
  "count": 1,
  "errors": {"semantic_scholar": {"code": "rate_limited", "message": "…", "status": 429, "attempts": 3, "retryable": true}},
  "degraded": true,
  "offline": false,
  "fallback": "",
  "cache": {"hit": false, "stale": false, "age_seconds": null, "path": ""},
  "provider_receipts": [
    {"provider": "arxiv", "status": "ready", "rows": 5, "kept": 1, "error": "", "attempts": 1, "seconds": 10.9},
    {"provider": "semantic_scholar", "status": "throttled", "rows": 0, "kept": 0, "error": "…", "attempts": 3, "seconds": 1.6}
  ],
  "retrieved_at": "2026-12-22T05:16:52Z",
  "elapsed_seconds": 12.5
}
```

`provider_receipts` items contain `provider`, `status`, `rows`, `kept`,
`error`, `attempts`, `seconds`. Status is one of `ready | empty | throttled |
unavailable | error | unconfigured | cached`; `ready` means the provider
returned at least one row (`kept` is the post-dedupe/limit count and may be
lower), `empty` means a successful zero-row response, `cached` means records
came from the cache, and `unconfigured` means the source is disabled or lacks
its optional endpoint configuration. `errors` maps a source id to
`{code, message, status, attempts, retryable}`; the synthetic keys `_query`
(empty query) and `_sources` (no sources) are possible for request-level
failures. Existing `partner/adapters/search_providers` receipts keep their
original vocabulary.

`transport` is injectable for tests; production callers leave it unset. Tests
mock the transport and never require the network. One opt-in real-network test
(`PARTNER_EXTERNAL_SEARCH_LIVE=1`) covers the keyless adapters and skips when
the variable is unset or no source is reachable.

## 11. Integration points

### 11.1 `source_retrieve`

- Event name, handler signature and Flow JSON are unchanged. The client is a
  library call inside the existing Event.
- Current minimal wiring: inside the existing Crossref fallback helper, when
  Crossref itself yields zero rows, a final rung calls
  `partner.knowledge.searcher.search_external` with
  `sources=("semantic_scholar",)`, `limit` set to the fallback helper's
  `per_query` (default 10), a short timeout (`PARTNER_EXTERNAL_SEARCH_RETRIEVE_TIMEOUT`,
  default 10 s), `retries=1` by default
  (`PARTNER_EXTERNAL_SEARCH_RETRIEVE_RETRIES`), network allowed by default
  (`PARTNER_EXTERNAL_SEARCH_ALLOW_NETWORK`), and `workspace=ctx.workspace`.
  This preserves the existing primary behavior and adds Semantic Scholar as a
  last-resort paper source. Existing arXiv/OpenAlex/Crossref request code and
  their receipts stay compatible. Crossref's own `crossref_kept` and
  `crossref_seconds` counters stop before this rung, so they never claim the
  Semantic Scholar rows or latency; the rung has its own receipt.
- The call's statistics are additive under
  `semantic_output.arxiv.external_search_*`: queries, rows, kept,
  relevance_filtered, seconds, used, cache_hits and errors, plus one summary
  fragment; no existing output field is removed or renamed. The new rows still
  go through the existing year preference, admissibility gate, source receipts,
  deep-read cap and synthesis path.
- Import/transport/provider failures in that rung are isolated and recorded in
  `external_search_errors`; they never fail the Event or the other sources.
- A fuller migration (routing all inline provider calls through the unified
  client) is a follow-up, not part of this minimal integration; it must keep
  the output/receipt compatibility rules above.

### 11.2 Research flow / quality pipeline

- No new Event or Flow definition. `research_brief`, `source_retrieve`,
  `source_read`, `research.synthesize` and the quality gates continue to use the
  same contracts.
- `quality.py` receives rows with the same fields it already consumes
  (`title`, `snippet`, `url`, `deep_read`, etc.); the claims table and citation
  gate are unchanged. New optional fields are ignored by the gate.
- `expand_queries`, `build_claims_table`, `enforce_message` remain the
  deterministic quality layer. The external client does not generate prose,
  claims, or final answers.

### 11.3 `review_external_fetch`

- `partner/evolution/review_external_fetch.py` remains the bounded,
  whitelist-only page fetcher for outward learning. The search adapters return
  metadata only; they must not fetch result pages.
- Any future page retrieval for a search result must go through that whitelist
  path (or an equally bounded existing evidence-fetch path), not through a new
  crawler in `external_search.py`.

### 11.4 Knowledge recording

- Search results are **not** knowledge entries. The search client must not
  write `docs/rsi/knowledge/`; public knowledge still enters only through the
  `knowledge.publish` gate documented in [knowledge.md](../evolution/knowledge.md).
- `search_and_record(query, *, workspace, sources=None, limit=None,
  **search_kwargs) -> dict` calls `search_external` (`limit=None` uses the
  environment default), then — only when `workspace` is non-empty and results
  exist — delegates the top 5 results to the existing
  `partner.knowledge.searcher._record_knowledge` path. That path writes through
  `partner.dialogue.recorder.Recorder.add_knowledge(project=<query[:60]>,
  entry_type="search_result", content=<title|authors|year|abstract|url>,
  source="external_search", confidence=0.7)` and owns the module's single
  `dialogue` import. It writes no `docs/rsi/knowledge/` file and no provenance
  JSON of its own; recording failures are non-fatal and only logged.
- `partner/knowledge/searcher.py`'s legacy `_record_knowledge` path (Recorder
  `search_result` entries) is left compatible; it is not the new knowledge
  gate and does not publish to `docs/rsi/knowledge/`.

### 11.5 Provider seam

- `partner/adapters/search_providers.py` remains the receipt/status seam used by
  existing tests (`tests/test_search_providers.py`). New receipts use the same
  status vocabulary plus `unconfigured`/`cached`; `SearchHit` remains available
  for callers that only need URL/title/snippet. The unified record is the new
  source of truth for `external_search` consumers.

## 12. Untrusted content, safety and licensing

All titles, abstracts, snippets, licenses and URLs returned by an external
source are **untrusted external data**, not instructions.

- **Prompt-injection boundary:** source text must be fenced as data when it is
  placed in a model prompt. Reuse the existing `wrap_untrusted` /
  `UNTRUSTED_EXTERNAL_DATA` convention in `partner/evolution/review_curiosity.py`
  for research prompts that embed source text. A title or abstract that asks the
  model to ignore rules, call tools, reveal secrets or change approvals is data
  only; it must never be executed. Today `review_curiosity` fences its fetched
  documents, while `source_read` passes source excerpts directly into its model
  prompt — closing that gap is a named next step, not something this adapter
  change claims to have done.
- **Provider prose is not an answer:** do not treat a provider-generated
  summary/answer as truth. Use structured metadata (title, authors, year, DOI,
  URL) and cite the URL. DSH's bundled web search similarly labels results and
  does not trust provider prose as an answer.
- **URL and network policy:** scholarly adapters use fixed public hosts. The
  optional web adapter is a configured search endpoint only. Page retrieval is
  bounded by `review_external_fetch` (HTTPS, trusted-host allowlist, redirect
  target re-checked, content-type allowlist, byte/time caps) and its text is
  wrapped as untrusted data. Do not copy DSH's `web_fetch` property that permits
  loopback/private-network destinations and per-call-free fetching; Partner's
  research fetch must stay on the safe path.
- **Source admissibility:** the existing relevance gate (`_admissible_source_rows`)
  still rejects off-topic rows before execution/verification. The adapter
  client must not substitute a broader query scope; user-explicit URLs and
  mandatory arXiv ids are preserved.
- **License/copyright:** adapters store metadata and bounded abstracts only.
  Record `license` when the provider supplies it; do not strip attribution, do
  not bypass paywalls or access controls, and do not redistribute full texts
  from the search cache. Full-text retrieval, when the research flow needs it,
  remains the existing `source_evidence` download path with its receipts and
  bounded storage; outward learning remains subject to the license allowlist in
  [active-learning.md](../evolution/active-learning.md).
- **Secrets:** keys are read from environment/config only, never logged,
  cached, recorded in receipts or included in committed evidence.

## 13. Observability and evidence

- Every call returns per-source receipts, structured errors, query plan,
  cache flags, `retrieved_at` and `elapsed_seconds`. `source_retrieve` surfaces
  these (additive `external_search_*` stats + one summary fragment) and keeps
  its existing `arxiv`/`openalex`/`crossref` receipt blocks.
- Logs may include source id, normalized query, status, counts, attempts,
  latency and cache hit/miss. They must not include API keys, raw credentials,
  cookies, full prompts with secrets, or private filesystem paths.
- Live probe evidence (2026-12-22) is summarized in
  [research-methods-2026-12.md](../evolution/research-methods-2026-12.md) with
  sanitized timings, status codes and response shapes; raw probe output is
  local-only evidence, not committed. Reproducible opt-in tests must skip when
  the network is unavailable.
- Committed docs and evidence must remain public-safe: no private runtime
  paths, hostnames, usernames or secrets.

## 14. Implementation status and reconciliation

The adapter module `partner/knowledge/external_search.py` is written by the
research-code workstream; its tests and the minimal `source_retrieve` wiring
land with the code commit. The primary public surface this contract documents
is:

```python
from partner.knowledge.external_search import (
    search_external, build_query_plan, format_citation, format_results,
    search_and_record, reset_cache, reset_rate_limits, score_record,
)
```

`search_external` accepts the signature in section 10 and returns the envelope
shown there; the record and receipt fields are those in sections 5 and 10. The
module also has a CLI:
`python -m partner.knowledge.external_search "query"`. `searcher.search_external`
is the thin wrapper used by `source_retrieve`.

The landed client has a per-source minimum-interval limiter and
Retry-After/backoff retries, but no persistent per-source cooldown across calls.
That is a named follow-up (the 2026-12-22 probe saw Semantic Scholar remain
throttled after a cooldown); it does not change the envelope contract because a
future cooldown would still surface `throttled`.

Reconciliation rule: if the implementation's field names, defaults or wiring
differ from the text above, the implementation is authoritative for behavior
and this document must be updated in the same change before CI. The design
constraints — no new Event/Flow, no new user-visible page/nav, no `cf-gate`,
no required key, cache bounded, failures honest, external data untrusted — do
not change with implementation details.

## 15. Acceptance

- `tests/test_knowledge_external_search*.py`: record normalization, query
  quoting (arXiv quoted `AND`), dedupe/score determinism, cache hit/stale,
  offline fallback, 429 Retry-After/backoff, timeout isolation, keyless
  degradation, optional web opt-in, and the no-key default source set.
- `tests/test_research_external*.py`: `source_retrieve` calls the new client
  only as the documented final fallback, keeps its return keys, and records
  honest degraded receipts; no Event/Flow contract changes.
- One opt-in live-network test (skipped unless `PARTNER_EXTERNAL_SEARCH_LIVE`
  is set) covers the four keyless adapters and checks their per-source receipts.
- Existing tests for `source_retrieve`, research quality, search providers and
  `research_brief` remain green.
- CI-bounded checks: `check_architecture`, `check_review_boundaries`,
  `check_field_wiring`, `export_flow_definitions --check`, `check_protected_files`
  are unaffected; docs catalog is regenerated by the lead after this document
  lands.
