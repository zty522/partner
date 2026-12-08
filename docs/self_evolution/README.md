# Self-evolution Records

This directory stores daily records of Partner's runtime-driven improvement
cycles (mode `self_improvement`). Each topic gets one Markdown file per day
(Asia/Shanghai), appended by every actor (partner/user/codex/hermes) that
writes to it.

## File layout

```
docs/self_evolution/daily/YYYY-MM-DD.md
```

The day is the local date in Asia/Shanghai when the improvement ran. Files
that span midnight append by event date and link the original job_id.

## Each entry

Required fields per entry:

- `time` — ISO 8601 with timezone (Asia/Shanghai in display)
- `entry_id` — unique short identifier (e.g. `slfev-YYYYMMDD-<hash>`)
- `actor_type` — one of `partner`, `user`, `codex`, `hermes`
- `actor` — concrete identifier (instance, user id, agent name)
- `entry_type` — `trigger`, `observe`, `opportunity`, `experiment`,
  `release`, `rollback`, `review`, `correction`
- `Job/Flow/Event/Opportunity/Experiment ID` — links to authoritative records
- `source_version` — partner git head at run time
- `facts`, `hypotheses`, `verdicts` — separated so no speculation is recorded as fact
- `expectations` vs `actual` — frozen criteria
- `baseline` vs `candidate` — paired experiment summary
- `regression` — non-regression tests / common failures
- `failures` — failure events, root-cause analysis, recovery
- `production_effective` — final state after release gate
- `evidence_links` — paths to receipts (json, junitxml, log)

## States

- `recorded` — written, not yet verified
- `verified` — assertions confirmed by another entry or independent replay
- `superseded` — corrected by a later entry; never silently rewritten
- `blocked` — pending external input (env, user, etc.)

## Cross-references

- Learning-driven improvements are in `docs/active_learning/daily/`.
- Same opportunity across both ledgers is linked by `opportunity_id`
  and `experiment_id`. Do not duplicate full content.

## Authoring rules

- `actor_type=partner` means Partner runtime wrote this entry. Never
  impersonate `user` or `codex`.
- Corrections are appended as new entries with `supersedes` field. The
  original entry is preserved.
- The records are append-only; human edits are accepted via
  `correction/supersedes` lines, not by rewriting.
- Machine evidence lives in `state/` and `state/cycles/<job_id>/...`; the
  Markdown is the human-readable ledger.
