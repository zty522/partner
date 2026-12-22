---
id: rsi_interface_research_external
title: External research interface — multi-source scholarly retrieval
tier: L2
authority: canonical
updated_at: 2026-12-22
owner: partner
tags: [rsi, research, external, retrieval, arxiv, crossref, openalex, semantic-scholar, caching, rate-limit, citations]
schema_ref: ""
max_chars: 40000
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
        ├── per-source rate limiter / 429 cooldown / retry / timeout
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
| `arxiv` | `https://export.arxiv.org/api/query` | none | Atom `search_query`, `start`, `max_results`, `sortBy=relevance` | title, authors, year, venue, url, doi (when `arxiv:doi` exists), abstract, id (arXiv id), type (`preprint`/article), license (when present) |
| `crossref` | `https://api.crossref.org/works` | none; `mailto` polite-pool contact | `query.bibliographic`, `rows`, `select`, relevance | title, authors, year, venue (`container-title`), url, doi, abstract (JATS stripped), id (DOI), type, license |
| `openalex` | `https://api.openalex.org/works` | none; optional API key + `mailto` | `search`, `per-page`, `select` | title, authors (`authorships`), year, venue (`primary_location.source`), url, doi, abstract (rebuilt from `abstract_inverted_index`), id, type, license, citation_count |
| `semantic_scholar` | `https://api.semanticscholar.org/graph/v1/paper/search` | none; optional API key | `query`, `limit`, `fields` | title, authors, year, venue, url, doi (`externalIds.DOI`), abstract, id (`paperId`), type, license, citation_count |
| `web` (opt-in) | configured search endpoint (`PARTNER_WEB_SEARCH_URL`) | optional configured key | configured backend's search call | title, authors, year, venue, url, abstract/snippet, source=`web` — no DOI guaranteed |

### 4.1 arXiv

- Atom feed; parse `<entry>` title, id, summary, published, authors,
  `arxiv:primary_category`, `arxiv:doi`, `arxiv:journal_ref`.
- **Query syntax matters.** A bare unquoted multi-word `all:` query is parsed by
  the service as OR of the terms (observed 2026-12-22: an unquoted query was
  echoed back as `all:recursive OR all:self-improvement OR ...`). The adapter
  must build quoted terms joined with explicit `AND`
  (`all:"recursive self-improvement" AND all:"coding agent"`), never bare
  multi-word `all:` text. Category filters are optional and must not be
  hard-coded to a domain list.
- arXiv asks for polite spacing between API calls. The observed 429 response is
  plain text `Rate exceeded.` (`Content-Type: text/html`) with **no**
  `Retry-After`; a retry after roughly 50 seconds succeeded. The client must
  therefore combine pacing, a bounded retry, and a provider cooldown rather than
  hammering the endpoint.
- No API key. An optional `arxiv` adapter is always considered configured.

### 4.2 Crossref

- REST JSON: `message.items[]` with `DOI`, `title`, `author`, `issued`,
  `published-print`, `container-title`, `URL`, `abstract` (JATS), `license`,
  `type`; `message.total-results` is a relevance total, not a quality claim.
- Send a polite contact through `mailto`/User-Agent when configured
  (`PARTNER_RESEARCH_EMAIL`, `CROSSREF_MAILTO`). No key is required.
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
- No key required. Optional API key and `mailto` raise politeness/limits.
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
  `x-api-key`. It raises limits; never required.
- The unauthenticated pool is heavily shared. Observed 2026-12-22: HTTP 429,
  `Content-Type: application/json`, body
  `{"message": "Too Many Requests. Please wait and try again or apply for a key for higher rate limits. ...", "code": "429"}`,
  `X-Cache: Error from cloudfront`, and **no** `Retry-After`. Treat Semantic
  Scholar as best-effort: short per-source budget, bounded attempts, cooldown
  after 429, and never let it block the other sources.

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
| `PARTNER_RESEARCH_EMAIL` | polite contact used in User-Agent/mailto | no |
| `OPENALEX_MAILTO` | OpenAlex polite contact | no |
| `CROSSREF_MAILTO` | Crossref polite contact | no |
| `PARTNER_WEB_SEARCH_URL` | enable optional web search endpoint | no (web off when unset) |
| `PARTNER_WEB_SEARCH_KEY` | optional key for the web endpoint | no |
| `PARTNER_EXTERNAL_SEARCH_TIMEOUT` | per-request timeout in seconds (default 20) | no |
| `PARTNER_EXTERNAL_SEARCH_RETRIES` | retries after the first attempt (default 2 → 3 attempts) | no |
| `PARTNER_EXTERNAL_SEARCH_CACHE_TTL` | cache TTL in seconds (default 86400) | no |
| `PARTNER_EXTERNAL_SEARCH_CACHE_MAX_ENTRIES` | disk cache bound (default 200) | no |

Keys are never logged, echoed in records, or written to the cache. A key that
is rejected (401/403) is dropped for subsequent calls and the source is retried
keylessly when possible; the receipt reports the degradation instead of failing
the whole search.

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
  "id": "W…",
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

- `title` is required and non-empty after whitespace collapse; records with no
  title are dropped. `authors` is an ordered list (possibly empty). `year` is an
  integer or `null`. Missing values are `""`/`[]`/`null`, never invented.
- `url` must be an `http(s)` landing URL. Prefer the DOI resolver or the
  provider's landing page; never a raw API endpoint. `doi` is stored bare (no
  `https://doi.org/` prefix); `id` is provider-native.
- `source` is the adapter id that produced the record, and is **not** rewritten
  to `cache` when served from cache. Cache provenance is reported in the
  envelope (`cache`), and `retrieved_at` remains the original fetch time.
- `abstract` is bounded (implementation truncates long abstracts; its default
  is the record cap, not a full text). `venue` is a display name, not a
  provider URL.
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
  adapter mapping uses `snippet = abstract[:400]`, `published = ""` or the
  source's provided date, `published_year = year`, and
  `source_kind = "paper"` for scholarly records; provider metadata is appended
  only additively.

## 6. Query building

Query construction is deterministic at the boundary, even when an LLM was used
earlier by `source_retrieve` to plan queries:

1. Take only the current request, current attachment excerpt and the current
   `source_plan`/caller queries. Never read old notes, previous projects or
   stale checkpoints.
2. Drop file names, execution ids, hashes, URLs and other noise tokens
   (`*.json`, `*.csv`, `job_*`, `flow_*`, `artifact_*` etc.) from query text.
3. Strip year tokens from free-text queries; year bounds are request options
   (`year_from`/`year_to`) and a result-side preference/filter, not a query word.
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

`build_query_plan(...)` exposes the plan (normalized query plus per-source
queries) so receipts can record what was actually sent. A query plan must be
reproducible from the same request; no hidden state may change it.

## 7. Deduplication, scoring and ranking

- **Deduplication:** first by normalized DOI, then by normalized title
  (case-folded, punctuation/whitespace folded, leading articles removed). The
  winner keeps the highest-ranked record; missing fields may be filled from the
  duplicate; `also_in` records the other providers. The original `query` is
  retained on the winner.
- **Scoring:** deterministic, no model. Source implementation:
  `0.6 × query-term overlap + 0.2 × recency + 0.1 × log-scaled citations + 0.1 × source weight`.
  The overlap compares normalized query terms with title/abstract/venue terms;
  recency and citation terms are bounded and normalized. Source weight encodes
  configured provider priority (web lower than scholarly adapters). The score is
  clamped to `[0, 1]`.
- **Ordering:** sort by `score` descending, then tie-break by source order,
  year descending, normalized title, then id. Providers are interleaved by rank
  before dedupe/score where multiple providers contribute, so one provider
  cannot dominate the candidate pool. The final list is capped by `limit`
  (default 10).
- **Year preference:** when the request names a year, the result prefers
  matching years but falls back to recent work when too few matches exist; the
  existing soft-filter behavior is preserved. An explicit `year_from`/`year_to`
  is a bound on the result set.
- **Relevance gate:** after retrieval, the existing admissibility gate
  (`_admissible_source_rows` / `_paper_relevant`) still runs in
  `source_retrieve`. The client must not bypass it. Explicit user URLs and
  mandatory arXiv ids are always kept. Rows without a title/snippet cannot be
  judged and are kept, matching current behavior.

## 8. Citation formats

`format_citation(record, style="apa")` is a pure function over a unified record.
It accepts exactly the style values `apa`, `mla` and `plain`; an unknown style
falls back to `apa`. It must never invent missing authors, years, venues or
DOIs; missing parts are omitted. Markdown links (a title label pointing at the
URL) are the citation form required by the research quality gate
(`enforce_message`); that link form is produced by the existing research/quality
path, not by these three writers. A BibTeX writer is a named next step, not an already-shipped format in
this change. `format_results(payload_or_records, *, style="apa", max_items=10)`
uses the same three styles, renders a compact list for text surfaces, and must
remain safe when a record has missing fields.

Citation formatting never inserts links into user prose by itself; the
deterministic citation/template gate in `quality.py` remains the enforcement
point, and adapters do not alter its link accounting.

## 9. Reliability: caching, rate limits, 429, retries and timeouts

### 9.1 Caching

- Two layers: an in-process cache and an optional bounded disk cache at
  `<workspace>/state/knowledge/external_search_cache.json` (atomic writes,
  bounded entries by `PARTNER_EXTERNAL_SEARCH_CACHE_MAX_ENTRIES`, default 200).
- TTL default 86400 seconds (`PARTNER_EXTERNAL_SEARCH_CACHE_TTL`). Cache keys
  include source, normalized query, limit and request options; a changed key
  never returns another query's records.
- Only normalized records and minimal metadata are cached — no API keys, no
  cookies, no raw response bodies. `retrieved_at` is the original fetch time.
- The envelope reports `cache: {hit, stale, age_seconds, path}`. A stale cache
  may be used only as the explicit offline fallback; it is never presented as
  fresh live data.

### 9.2 Rate limiting and cooldown

- One serializer per source; requests to the same endpoint are spaced. arXiv
  uses a multi-second gap; Crossref/OpenAlex/Semantic Scholar use a low-rate
  public pool and must not be burst-called.
- HTTP 429: honor `Retry-After` when present (seconds or HTTP-date) but clamp
  it to a bounded wait; when it is absent or too long, do not sleep the whole
  flow. Put that source in cooldown (provider-specific, bounded), mark its
  receipt `throttled`, and continue with the other sources. arXiv's observed
  cooldown and Semantic Scholar's observed 429 behavior are the reasons for
  this rule.
- A source in cooldown is skipped on later calls within the same process; this
  is a timestamp check, not a long sleep.
- `reset_rate_limits()` clears the cooldown state for tests/diagnostics.

### 9.3 Retries and timeouts

- Retries: idempotent GET only; default 2 retries after the first attempt
  (`PARTNER_EXTERNAL_SEARCH_RETRIES`), exponential backoff with bounded jitter.
  Do not retry non-retryable 4xx responses. A 429 should prefer failover to
  another source rather than an aggressive retry loop.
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
  limits. A malformed/rejected key is dropped; the receipt reports it.
- **Partial failure:** successful sources' records are returned; failed sources
  are listed in `errors` and their receipts are `throttled` / `timeout` /
  `error` / `unavailable`. `ok` stays true for a degraded search.
- **Offline / cache fallback:** if all live attempts are disabled/unavailable
  and the cache has records, return them (within the stale allowance) with
  `offline=true`, `degraded=true`, `fallback="cache"` and `cache.stale=true`
  when applicable. If there is no cache, return zero records with the same
  honest flags and populated `errors`; never synthesize a source.
- **Empty is not an error:** a live source that returns zero rows is `empty`;
  the aggregate may still be `ok` with no results. The summary output tells the
  user/research flow which sources were tried and why results are missing.
- **No silent provider substitution:** errors name the source; a cached result
  is never reported as a fresh live result.

### Result envelope

`search_external(query, *, sources=None, limit=10, workspace="",
allow_network=True, timeout=None, user_agent=None, retries=None, cache_ttl=None,
year_from=None, year_to=None, transport=None) -> dict` returns:

```json
{
  "ok": true,
  "query": "…",
  "normalized_query": "…",
  "query_plan": ["…"],
  "results": [],
  "count": 0,
  "errors": {"semantic_scholar": {"code": "rate_limited", "message": "…", "status": 429, "attempts": 3, "retryable": true}},
  "degraded": false,
  "offline": false,
  "fallback": "",
  "cache": {"hit": false, "stale": false, "age_seconds": 0, "path": "…"},
  "provider_receipts": [],
  "retrieved_at": "2026-12-22T05:16:52Z",
  "elapsed_seconds": 1.2
}
```

`provider_receipts` items contain `provider`, `status`, `rows`, `kept`,
`error`, `attempts`, `seconds`. Status is one of `ready | empty | throttled |
unavailable | error | unconfigured | cached`; `ready` means at least one kept
record, `empty` means a successful zero-row response, `cached` means records
came from the cache, and `unconfigured` means the source is disabled or lacks
its optional endpoint configuration. Existing `partner/adapters/search_providers`
receipts keep their original vocabulary.

`transport` is injectable for tests; production callers leave it unset. Tests
mock the transport and never require the network. An opt-in real-network test
covers the keyless adapters and skips offline.

## 11. Integration points

### 11.1 `source_retrieve`

- Event name, handler signature and Flow JSON are unchanged. The client is a
  library call inside the existing Event.
- Current minimal wiring: after the existing paper fallback chain
  (arXiv → OpenAlex → Crossref) still yields no rows, the final rung calls
  `partner.knowledge.searcher.search_external` with
  `sources=("semantic_scholar",)`, `limit=6`, a short timeout (~10 s), `retries=1`,
  and `workspace=ctx.workspace`. This preserves the existing primary behavior
  and adds Semantic Scholar as a last-resort paper source. Existing
  arXiv/OpenAlex/Crossref code paths and their receipts stay untouched.
- The call's statistics are additive under
  `semantic_output.arxiv.external_search_*` (queries/rows/kept/errors/seconds)
  plus one summary fragment; no existing output field is removed or renamed.
  The new rows still go through the existing year preference, admissibility
  gate, source receipts, deep-read cap and synthesis path.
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
- `search_and_record(query, *, workspace, sources=None, limit=10,
  **search_kwargs) -> dict` calls `search_external`, then — only when
  `workspace` is non-empty and results exist — records the top 5 results into
  the **existing** dialogue Recorder through
  `partner.dialogue.recorder.Recorder.add_knowledge(project=<query[:60]>,
  entry_type="search_result", content=<title|authors|year|abstract|url>,
  source="external_search", confidence=0.7)`. That is the same Recorder path
  `searcher._record_knowledge` already uses. It writes no
  `docs/rsi/knowledge/` file and no provenance JSON of its own; recording
  failures are non-fatal and only logged.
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
  its existing `arxiv`/`openai`/`crossref` receipt blocks.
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

The adapter module, its tests and the minimal `source_retrieve` wiring are
implemented concurrently by the research-code workstream. The public surface
this contract documents is:

```python
from partner.knowledge.external_search import (
    search_external, build_query_plan, format_citation, format_results,
    search_and_record, reset_cache, reset_rate_limits,
)
```

`search_external` accepts the signature in section 10 and returns the envelope
shown there; the record and receipt fields are those in sections 5 and 10. The
module also has a CLI:
`python -m partner.knowledge.external_search "query"`. `searcher.search_external`
is the thin wrapper used by `source_retrieve`.

Reconciliation rule: if the implementation's field names, defaults or wiring
differ from the text above, the implementation is authoritative for behavior
and this document must be updated in the same change before CI. The design
constraints — no new Event/Flow, no new user-visible page/nav, no `cf-gate`,
no required key, cache bounded, failures honest, external data untrusted — do
not change with implementation details.

## 15. Acceptance

- `tests/test_knowledge_external_search*.py`: record normalization, query
  quoting (arXiv quoted `AND`), dedupe/score determinism, cache hit/stale,
  offline fallback, 429/retry/cooldown, timeout isolation, keyless degradation,
  optional web opt-in, and the no-key default source set.
- `tests/test_research_external*.py`: `source_retrieve` calls the new client
  only as the documented final fallback, keeps its return keys, and records
  honest degraded receipts; no Event/Flow contract changes.
- One opt-in live-network test (skipped offline) covers the four keyless
  adapters and records a sanitized receipt.
- Existing tests for `source_retrieve`, research quality, search providers and
  `research_brief` remain green.
- CI-bounded checks: `check_architecture`, `check_review_boundaries`,
  `check_field_wiring`, `export_flow_definitions --check`, `check_protected_files`
  are unaffected; docs catalog is regenerated by the lead after this document
  lands.
