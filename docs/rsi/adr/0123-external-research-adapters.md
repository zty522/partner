---
id: adr_0123_external_research_adapters
title: 0123 — External research adapters, unified records and reliability controls
tier: L2
authority: canonical
updated_at: 2026-12-22
owner: partner
tags: [adr, architecture, research, external, arxiv, crossref, openalex, semantic-scholar, cache, safety]
schema_ref: ""
max_chars: 30000
---

# 0123 — External research adapters, unified records and reliability controls

> Status: decision (2026-12-22)
> Trigger: user request to make Partner's external literature/material research
> reliable (arXiv/Crossref/OpenAlex/Semantic Scholar adapters, unified result
> shape, cache/rate limit/backoff/retry/timeout, offline fallback), integrated
> without breaking frozen Event/Flow contracts.

## Context

Partner's research flows reach external sources through `source_retrieve`
(`partner/events/research/active_learning.py`) and a legacy
`partner/knowledge/searcher.py`. The paths work, but provider code is inline and
duplicated:

- arXiv, OpenAlex and Crossref each have bespoke request code, row shapes,
  retry/cooldown behavior and statistics; Semantic Scholar is only in the legacy
  searcher and not in the main fallback chain;
- arXiv can return HTTP 429 with no `Retry-After`; a retry after roughly 50 s
  succeeded in the 2026-12-22 probe, while an unquoted multi-word query was
  parsed as an OR of terms;
- Semantic Scholar's keyless shared pool returned HTTP 429 throughout the same
  probe, with no `Retry-After`;
- Crossref and OpenAlex returned healthy JSON with useful rate headers;
- there is no shared cache, no unified provenance/score/dedupe layer, and no
  deterministic citation formatter beyond the existing markdown-link gate;
- the research prompt path embeds source excerpts without the untrusted-data
  fence already used by outward learning (`wrap_untrusted`);
- DSH, studied as a reference, keeps a clean provider seam and labels external
  content as untrusted, but ships no scholarly adapters, no result cache, no
  automatic retry, and its anonymous fetch reaches private hosts without
  per-call approval — properties Partner should not copy.

The change must not add user-visible pages or navigation, must not integrate a
`cf-gate`, and must not change frozen Event/Flow definitions. Partner is a
public repository: no keys, private paths or credentials may enter code, docs,
tests or evidence.

## Decision

Adopt a multi-source external research capability behind one internal library,
with these rules:

1. **One adapter client, five opt-in sources.** Add
   `partner/knowledge/external_search.py` with `search_external(...)` and the
   sources arXiv, Crossref, OpenAlex, Semantic Scholar by default, plus an
   optional web source that is off unless explicitly requested and configured.
   All four scholarly sources work without an API key. Optional keys
   (`S2_API_KEY`/`SEMANTIC_SCHOLAR_API_KEY`, polite `PARTNER_RESEARCH_EMAIL`/
   `OPENALEX_MAILTO`/`CROSSREF_MAILTO`) only raise limits. No source is
   mandatory and no key is required.
2. **One unified record.** Normalize every provider to
   `title, authors, year, venue, url, doi, abstract, source, score, retrieved_at,
   query` plus optional `id, type, license, citation_count, also_in`. Preserve a
   compatible row mapping in `source_retrieve`; do not leak provider quirks
   into Events.
3. **Deterministic querying, dedupe and ranking.** Build provider-specific
   queries (arXiv quoted terms joined by `AND`, year bounds as filters rather
   than query words), deduplicate by normalized DOI then title, use the
   requested source order as the deterministic tie-break, and score
   deterministically (`0.6 × query-term overlap + 0.2 × recency + 0.1 ×
   log-scaled citations + 0.1 × source weight`, with documented tie-breaks).
   No LLM scoring.
4. **Reliability controls.** In-process plus bounded workspace disk cache at
   `state/knowledge/external_search_cache.json`; per-source serial pacing;
   HTTP 429 handling with `Retry-After` clamping, bounded retry/backoff and
   per-source failover; per-source timeouts; and source-isolated errors that
   never fail the other sources or the Event. The landed client does not
   persist a per-source cooldown across calls; that is a named follow-up (the
   2026-12-22 probe saw Semantic Scholar stay throttled after a cooldown).
5. **Honest degradation.** Optional-key absence is normal (the keyless sources
   still run); rejected keys, partial failures, timeouts, 429s and offline mode
   are reported in per-source receipts and structured errors. A
   stale cache may be returned only as an explicit `stale_cache` fallback (or
   when the caller disables the network), with `degraded`/`fallback`/`cache`
   flags; `offline` is true only for a caller-disabled-network read. With no
   cache the result is an honest empty list (`ok=false`) with errors. No
   fabricated sources, no silent live/cache confusion.
6. **Minimal integration, additive only.** `source_retrieve` keeps its Event
   name, signature, Flow definition and existing output keys. The first
   integration adds the new client as the final fallback rung after
   arXiv → OpenAlex → Crossref, requesting Semantic Scholar, and records
   additive `external_search_*` stats. Existing arXiv/OpenAlex/Crossref paths
   and their receipts remain untouched. `searcher.search_external` is a thin
   wrapper; `searcher.search` remains compatible.
7. **Citation formats are pure functions.** `format_citation(record, style)` and
   `format_results(..., style=...)` support `apa`, `mla` and `plain` with safe
   omission of missing fields. The existing deterministic citation/template
   gate (`quality.enforce_message`) remains the enforcement point; search
   adapters never inject prose or links.
8. **Untrusted-content and license boundaries.** External records are data, not
   instructions. The optional web source is disabled by default and calls only a
   configured search endpoint; page retrieval stays with the bounded,
   whitelisted `review_external_fetch` path. The client stores metadata and
   bounded abstracts only, records `license` as a best-effort pass-through, and
   never publishes to `docs/rsi/knowledge` — knowledge still goes through the
   `knowledge.publish` gate.
9. **No new product surface.** No new user-visible pages, routes or navigation;
   no `cf-gate`; no new Event or Flow definitions; no change to frozen Event
   handler signatures. `review_external_fetch` and the existing research quality
   and admissibility gates remain in place.

## Switches, safety boundary and verification limits

This ADR does not introduce a user-visible research mode or a DSH-compatible
`web_search`/`web_fetch` surface. `sources=None` means the four scholarly
adapters; `web` requires both explicit source selection and a configured
`PARTNER_WEB_SEARCH_URL`. `allow_network=False` is cache-only/offline and is
reported as `offline=true`; the environment allow-network switch is used only
by the Semantic Scholar fallback in `source_retrieve`. `PARTNER_EXTERNAL_SEARCH_LIVE`
enables the opt-in network test, not normal operation. Timeout, retries, limit
and cache variables are deployment controls.

The mock-transport suite covers the deterministic client semantics and wiring.
The live test is opt-in and may skip, so it is not an endpoint availability or
performance guarantee. The DSH comparison is based on source inspection of the
installed package; no DSH model/provider request was made, and no claim is made
about deployments with different provider configuration. DSH's general web
operations label results as untrusted and bound output, but its examined
anonymous fetch can reach private/loopback destinations without per-call
approval. Partner therefore keeps page retrieval on existing bounded paths and
does not treat a configured web-search endpoint as proven safe or public.
Research prompt fencing and the broader `source_evidence.fetch` destination
policy remain known limitations/follow-ups, not completed protections.

## Alternatives considered

- **Extend the inline provider code in `active_learning.py`.** Rejected: it
  keeps three provider-specific row shapes and three retry policies in one
  Event, blocks cache and per-source receipts, and makes the legacy searcher a
  second implementation forever.
- **Adopt DSH's minimal web search/fetch model as-is.** Rejected: DSH has no
  scholarly adapters, no result cache, no retry/fallback, and its fetch is not
  safe by default (private destinations, no approval). Its untrusted labeling,
  provider seam and bounded output are worth borrowing; its reliability and
  fetch properties are not.
- **Require API keys for Semantic Scholar/OpenAlex to get stable limits.**
  Rejected for the default path: the feature must work keyless. Optional keys
  remain supported for higher limits; the keyless shared pool is best-effort.
- **Add a new research flow or user-visible "research" page.** Rejected: the
  existing research/Event path already carries retrieval, quality gates and
  receipts; a new surface would duplicate contracts and violate the product
  boundary.
- **Make the whole `source_retrieve` provider code call the new client at
  once.** Rejected for this change: the minimal final-fallback integration gives
  the new capability a real path and testable receipts while limiting
  regression risk. A later migration can remove the inline provider code under
  the same compatibility rules.

## Consequences

Positive:

- One place defines source behavior, record shape, scoring, caching and
  degradation; new sources can be added without touching Events.
- Research turns gain a keyless Semantic Scholar fallback, a shared bounded
  cache, per-source rate discipline and honest offline behavior.
- Every call is explainable: query plan, per-source receipts, attempts, errors,
  cache flags and timings.
- Frozen Event/Flow contracts and the existing quality/citation gates are
  preserved; no new user-visible surface is introduced.

Costs and trade-offs:

- The adapter module adds a second code path next to the existing inline
  provider calls until a fuller migration; both must be kept behavior-compatible.
- A bounded cache can serve stale metadata as an explicit `stale_cache`
  fallback; callers must surface the flags rather than treating it as fresh.
- Semantic Scholar/keyless limits and arXiv throttling can still reduce recall;
  the receipt semantics make that visible instead of pretending.
- Per-source serial pacing and retries add latency in exchange for reliability;
  the total must stay inside the Event budget.
- The research prompt path still needs the untrusted-data fence follow-up; the
  adapter change labels records and keeps the boundary but does not itself
  prove every prompt wrapper.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Vendor terms/rate limits change | Keyless defaults + bounded retries/failover; per-source receipts; opt-in live test; no dependency on one source |
| One source hangs or 429s | Per-source timeout and isolation; bounded retry/backoff; continue other sources; honest `throttled` receipt |
| Stale cache presented as fresh | Envelope `cache.stale`/`offline`/`degraded`; `retrieved_at` keeps original fetch time; offline only as explicit fallback |
| Provider prompt injection in titles/abstracts | Untrusted data labeling; reuse `wrap_untrusted` in research prompts (follow-up); URL whitelist; no tool execution from source text |
| SSRF via optional web source | Web source off by default; configured search endpoint only; page fetch stays with `review_external_fetch` (trusted host, HTTPS, redirect re-check) |
| Secret leakage | Keys read from env/config only; never logged/cached/recorded in receipts; committed evidence is sanitized |
| Copyright/license overreach | Metadata + bounded abstracts only; best-effort license field; no full-text redistribution from search cache; existing download/licensing paths remain |
| Frozen contract breakage | No new Event/Flow, no handler signature change; additive stats only; targeted tests and frozen contract checks by the lead |
| Catalog/CI drift | New docs carry front matter and `max_chars`; lead regenerates `docs/catalog.yaml`; docs check rejects private paths/secrets |

## Compliance and verification

- No new Event or Flow definition; `source_retrieve` signature unchanged.
- No new user-visible page, route or navigation; no `cf-gate` integration.
- Targeted tests: `tests/test_knowledge_external_search*.py`,
  `tests/test_research_external*.py`, plus the existing research/search tests.
- One opt-in live-network test skips when offline; the 2026-12-22 probe evidence
  is summarized in
  [research-methods-2026-12.md](../evolution/research-methods-2026-12.md).
- Public-safety checks: no private paths, hostnames, usernames, keys or
  credentials in code, tests, docs or evidence.
- Lead runs the integration checks and docs catalog regeneration; this ADR
  itself adds no protected-path change.

## References

- Design contract: [research-external.md](../interfaces/research-external.md)
- Comparative report and probe: [research-methods-2026-12.md](../evolution/research-methods-2026-12.md)
- Existing contracts: [research_brief.md](../interfaces/research_brief.md),
  [research_quality.md](../interfaces/research_quality.md),
  [source-admissibility.md](../evolution/source-admissibility.md),
  [active-learning.md](../evolution/active-learning.md),
  [knowledge.md](../evolution/knowledge.md)
