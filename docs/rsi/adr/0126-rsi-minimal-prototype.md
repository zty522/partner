---
id: adr_0126_rsi_minimal_prototype
title: "0126 — Minimal RSI Prototype: Candidate, Verifier, Human Gate, Promotion and Rollback"
tier: L2
authority: canonical
updated_at: 2026-12-22
owner: partner
tags: [adr, architecture, rsi, evolution, verifier, human-gate, promotion, rollback, ledger]
schema_ref: ""
max_chars: 30000
---

# 0126 — Minimal RSI Prototype: Candidate, Verifier, Human Gate, Promotion and Rollback

> Status: accepted for the minimal prototype (2026-12-22). This ADR records the
> small real loop already implemented in `partner/evolution/rsi_*.py`. It is a
> research prototype and a separate candidate path, not the production
> evolution loop. Operational detail and examples are in
> [RSI minimal prototype](../evolution/rsi-prototype-2026-12.md).

## Context

The RSI goals and roadmap (ADR 0117) and the candidate-lifecycle sketch describe
a self-improvement loop that must not promote a change on a narrative or a model
claim. Existing evolution modules provide parts of the machinery: the
append-only hash-chained `partner/evolution/ledger.py`, outcome and benchmark
gates, evidence-gate components, protected-file review, and proposal/approval
stores. What was missing was one small, executable path that connects a
content-addressed candidate to deterministic verification, an explicit human
decision and a reversible promotion.

The 2026-12 RSI brief also requires that this prototype does **not** wire an
external causal gate (cf-gate) and does not add navigation, pages, event
definitions or flow handlers. The prototype therefore has to be self-contained
and honest about its trust boundary.

## Decision

1. **Implement one minimal real flow.** The flow is
   `propose -> verify -> approve -> promote -> rollback`:

   - **propose** validates a JSON candidate spec, reads base hashes from the
     repository and saves a content-hashed candidate record;
   - **verify** runs the caller's command list against an untouched baseline
     copy and a candidate copy in a temporary tree, then writes hash-bound
     evidence;
   - **approve** records an explicit human approval or rejection bound to the
     candidate hash and the evidence hash;
   - **promote** applies the candidate only when the evidence is `verified`, a
     matching human approval exists (plus a protected-file review when
     required), the live targets still match the candidate base hashes and the
     evolution ledger chain verifies;
   - **rollback** restores the pre-promotion files and records the rollback.

2. **Keep the candidate a proposal.** `RsiCandidate` is immutable and
   content-addressed. A change is either replacement text or a unified diff
   that must match exactly one location; there is no fuzzy patch application.
   `build_candidate` rejects schema errors, path escapes and targets in the
   immutable core. `load_candidate` recomputes the content hash and fails
   closed on mismatch.

3. **Use deterministic verification, not model judgment.** The verifier
   executes argv lists (no shell), with a `python`/`pytest` executable
   allowlist, per-command timeouts, a sanitized environment and no network code
   of its own. The pass rule is: every candidate command exits 0 without a
   timeout and no command that passed on the baseline fails on the candidate.
   Evidence includes argv, before/after exit codes, stdout/stderr digests,
   target hashes and the candidate/base hashes.

4. **Make checks non-delegable and test integrity deterministic.** A candidate
   may not modify a test file, `conftest.py` file or pytest configuration that
   one of its own verification checks relies on. The verifier derives the
   frozen set from the check argv (explicit test file args, recursive test
   directories, the pytest `conftest.py` chain and pytest configuration files)
   rather than freezing all of `tests/`. An overlapping candidate target is
   `rejected` before any check runs. Legitimate source changes and edits to
   unreferenced test files remain allowed. The evidence records the rule and
   the frozen/blocked paths.

5. **The human gate is non-delegable.** No model, verifier result or candidate
   content can substitute for a human approval record. Approvals and
   rejections are hash-sealed local records that must name the exact candidate
   hash and evidence hash; promotion reads the latest record and refuses a
   mismatch. A protected (non-immutable-core) path additionally requires a
   separate human protected-file review bound to the same hashes. The
   promotion gate never infers approval from a passing check.

6. **Promotion is reversible and lineage-aware.** A promotion records
   backups, per-target pre-hashes, a rollback pointer, a promotion id and the
   parent active promotion for overlapping targets. Rollback verifies backup
   hashes, restores or removes the target files, and records a rollback
   record. Promotion is idempotent for an already-active candidate hash.

7. **Reuse the existing evolution ledger read-only.** Approval, protected
   review, promotion and rollback events are appended through
   `partner.evolution.ledger.append_event` under the subject
   `rsi:<candidate_id>`. The ledger's hash chain and external anchor therefore
   cover this history. Before applying a promotion, the gate calls
   `ledger.verify_chain` **read-only**. A broken chain or a missing/unmatched
   external anchor fails closed: the gate records a `reject` decision in its
   local decision log (without appending a new event to the compromised
   ledger) and leaves the live tree unchanged. `ledger.py` itself is not
   modified.

8. **Keep the core immutable.** The prototype's immutable-core list mirrors
   the gate/schema, evaluation-script, approval/safety/audit and secrets
   categories of `scripts/protected_files.json`, plus its own gate code and
   tests (`partner/evolution/rsi_*.py`, `tests/test_evolution_rsi*.py`).
   Candidates that target the core are refused at construction; verifier and
   promotion gate reject such records even if they were constructed with
   `allow_immutable=True` to record a refused attempt.

## What is deliberately NOT wired

- **No cf-gate.** No cf-gate import, path, dependency or verdict is used.
- **No evidence-gate/outcome-gate/feature-acceptance invocation.** The
  prototype does not call the evidence-gate component, `outcome_gate.py`,
  `review_policy.py`, `feature_acceptance.py`, `benchmark_gate.py` or the
  evidence-gate A/B/C runner. It is not wired into `lab.py`, `daemon.py`,
  `apply_pipeline.py` or `production_apply.py`.
- **The evidence-gate adapter slot stays empty.** No verdict is fabricated
  from `evidence_gate_adapter.py`; the verification evidence bundle is
  self-contained and can be adapted separately.
- **No new event/flow definitions, UI, navigation, pages, routes or database.**
  The prototype is a library plus a small human CLI. Its `evolution.rsi_*`
  records are ledger events, not new event-flow definitions.
- **No autonomous loop or candidate generator.** A human or caller authors the
  spec; there is no daemon, automatic trigger or model that proposes changes.

## Limitations

- **Approval records are local and unsigned.** Hash binding and the ledger
  anchor detect accidental edits and history tampering, not human identity. A
  process with workspace write access can forge a consistent local record.
  Production needs an authenticated human approval route and/or a signed
  approval record.
- **No OS/network sandbox.** The verifier uses an argv allowlist, timeouts and
  a sanitized environment, but a Python command can still open a socket or
  write outside the repository. Production should use an OS/container sandbox
  with network isolation.
- **Candidates are hand-authored.** `propose` reads a hand-written JSON spec;
  turning failures or feedback into hypotheses, patches and evidence refs is
  out of scope. `risk` is metadata only.
- **Test integrity is argv-derived.** The rule freezes explicitly referenced
  test files/directories, the pytest `conftest.py` chain and pytest
  configuration files. It does not freeze arbitrary helper modules imported by
  a test or all of `tests/`; a stronger held-out evaluation needs an isolated
  evaluation checkout.
- **Verification cost.** The workspace is copied twice per run; large trees
  should target a smaller subtree in a future version.
- **Durability split.** Local JSONL records and their ledger events are written
  separately, so an interrupted write can leave one without the other.
  Promotion checks the local records.

## How to run

The CLI is in `partner/evolution/rsi_gate.py`; all paths are workspace/repo
paths supplied by the operator. Verification checks are a JSON list of
`{"name", "argv", "timeout"}` objects.

```bash
python -m partner.evolution.rsi_gate propose \
  --workspace <ws> --repo <repo> --spec <spec.json> [--base-revision <rev>]
python -m partner.evolution.rsi_gate verify \
  --workspace <ws> --candidate <id> --source <repo> --checks <checks.json>
python -m partner.evolution.rsi_gate approve \
  --workspace <ws> --candidate <id> --evidence-hash <hash> \
  --reviewer <name> --reason <text> [--decision approve|reject]
python -m partner.evolution.rsi_gate promote \
  --workspace <ws> --candidate <id> --repo <repo>
python -m partner.evolution.rsi_gate rollback \
  --workspace <ws> --candidate <id> --repo <repo>
```

The same operations are available as Python functions
(`build_candidate`/`save_candidate`, `verify_candidate`, `record_approval`,
`record_protected_review`, `promote_candidate`, `rollback_promotion`). Tests
live in `tests/test_evolution_rsi.py` and use temporary repositories and
workspaces; the external ledger anchor is directed into the test temporary
directory via `PARTNER_EVOLUTION_ANCHOR_DIR`.

## Consequences

- The prototype makes the minimum trustworthy chain explicit: content hash,
  deterministic evidence, human approval hash, protected review when needed,
  ledger chain and external anchor, and a rollback pointer.
- It stays outside the production evolution loop and outside cf-gate, so it can
  be audited and hardened without changing existing gates or user surfaces.
- The main remaining work is authenticated human approval, OS/network
  isolation, held-out evaluation and a candidate generator, not wiring this
  path into the production daemon.

## References

- [RSI minimal prototype](../evolution/rsi-prototype-2026-12.md)
- [RSI landscape 2026-12](../evolution/rsi-landscape-2026-12.md)
- [Candidate lifecycle](../evolution/candidate-lifecycle.md)
- [Gates](../evolution/gates.md)
- [ADR 0117 — RSI goals and roadmap](0117-rsi-goals-and-rsi-docs-benchmark-redesign.md)
- [ADR 0124 — Simulation embedding workbench](0124-simulation-embedding-workbench.md)
