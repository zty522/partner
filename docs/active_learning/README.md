# Active-learning Records

This directory stores daily records of Partner's external-learning-driven
improvement cycles (mode `learning_improvement`). Same conventions as
`docs/self_evolution/` but the entry_type values emphasize the learning arc.

## File layout

```
docs/active_learning/daily/YYYY-MM-DD.md
```

## Each entry

Required fields per entry:

- `time`, `entry_id`, `actor_type`, `actor` — same as self_evolution
- `source_type` — `paper`, `official_doc`, `github_commit`,
  `github_release`, `repo_reading`
- `source_uri` — resolvable reference (paper DOI, official doc URL, GitHub commit URL)
- `source_version` — paper version, doc version, or git commit SHA
- `capability` — internal Partner capability the source is being compared against
- `local_compare` — one of `adopt_for_experiment`, `need_more_evidence`,
  `already_present`, `not_applicable`, `knowledge_only`
- `local_compare_reasoning` — short paragraph citing local code or contracts
- `adaptation_design` — minimum local adaptation (code / prompt / config / skill / flow)
- `opportunity_id` — shared with `docs/self_evolution/daily/` if it leads to an experiment
- `experiment_id` — shared when learning triggers a self-evolution cycle
- `facts`, `hypotheses`, `verdicts` — separated
- `evidence_links` — paths to receipts

## Source attribution

- Quote or paraphrase only what the cited source actually says.
- Distinguish author claims, evidence in the paper/code, and local
  inference. Do not collapse them into one statement.
- Include license and reusability status when copying code.

## Cross-references

- When learning leads to a self-evolution, the
  `docs/self_evolution/daily/` entry carries the experiment details and
  this file carries only the source-comparison and design summary.

## Correction policy

Same as self_evolution: append-only, corrections are new entries with
`supersedes`. Never silently rewrite.
