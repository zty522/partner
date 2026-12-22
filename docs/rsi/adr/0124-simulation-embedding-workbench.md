---
id: adr_0124_simulation_embedding_workbench
title: "0124 — Embed Simulation as a Partner Workbench Capability"
tier: L2
authority: canonical
updated_at: 2026-12-22
owner: partner
tags: [adr, architecture, simulation, workbench, reproducibility, identifiability, evidence, human-gate]
schema_ref: ""
max_chars: 30000
---

# 0124 — Embed Simulation as a Partner Workbench Capability

> Status: proposed (2026-12-22). The technical decision is recorded here; the
> implementation follows the staged delivery below after lead/user confirmation.
> This change itself is documentation only. The full design is
> [Simulation Embedding Design](../design/simulation-embedding-design-2026-12.md).

## Context

Partner is a local-first agent harness with a single conversation entry and an
existing execution layer: Jobs, Event Flows, task graphs, leases and fencing,
node-level checkpoint recovery, EventLedger receipts, and a human approval
discipline. The December 2026 discussion asked for a scientific workbench in
which simulation evidence participates in a *discussion* rather than in an
autonomous paper pipeline. The planned inner engine is `biomech_platform`;
Partner is the outer workbench that makes its evidence traceable, reproducible
and arbitrable.

The gap is real: Partner can run code and call models, but without a workbench
contract a simulation result is prose. A user cannot reliably trace a material
parameter to its source, reproduce a run from its declared inputs, determine
whether a claimed improvement survives a rival parameter set, or see who
accepted a verdict on what independent data. The scientific context is
cardiac mechanics. The eight-parameter Holzapfel–Ogden passive law and
in-vivo strain inference illustrate the identifiability problem: in-vivo
circumferential strain alone is not sufficient to uniquely estimate all
parameters (Lazarus et al., 2022), and a fit improvement can be an artefact of
parameter compensation unless a rival arm is tested.

Three 2026 systems inform the pattern without being copied. CytoBridge
([bioRxiv 2026](https://doi.org/10.64898/2026.11.04.764438); method predecessor
[arXiv:2505.11197](https://arxiv.org/abs/2505.11197)) is a strong engine that
should be hostable without re-implementing the workbench runtime. CellCompass
([bioRxiv 2026](https://doi.org/10.64898/2026.10.23.761350)) couples a scientific
agent with an extensible engine and a context-isolated reviewer. Biomni
([Science 2026](https://doi.org/10.1126/science.adz4351)) combines
retrieval-augmented planning with code-based execution; it shows the value of
explicit resources and an action space, and the risk of treating generated code
as self-authenticating evidence.

Constraints in force:

- the cf-gate integration is suspended for this version; no external verdict
  package is wired, and the external evidence-gate adapter slot stays empty;
- the existing RSI promotion/evidence gate and its ledger remain the promotion
  mechanism and must not be used to count simulation claims;
- no new user-visible navigation, page, route or second entry; no new runtime,
  database, cron or scheduler;
- existing frozen event/flow definitions are not modified by this decision;
- discussion-first product positioning: no autonomous paper factory.

## Decision

1. **Embed simulation as a workbench capability, not a new product.** The inner
   engine computes under a frozen input/output contract; Partner owns
   provenance, orchestration, arbitration and audit. The engine has no
   dependency on Partner and cannot write Partner state. The only user entry
   remains the existing conversation.
2. **Use seven durable entities with field-level contracts.** ParameterEvidence,
   DataAsset, ModelSpec, Run, Experiment, Claim+Verdict and Review are immutable
   scientific records with explicit source, hash, applicability and
   identifiability fields. A correction is a new revision, never an overwrite.
3. **Adopt W0–W4 with human gates.** W0 parameter evidence; W1 prior modeling;
   W2 model coupling and pre-registration; W3 inversion and prediction; W4
   validation and verdict. Mandatory gates are G0 (parameter/data acceptance),
   G2 (pre-registration) and G4 (verdict acceptance); G1/G3 are conditional on
   cost or risk.
4. **Make claims discussion-first and falsifiable.** Every substantive claim
   names a pre-registered metric, criterion, independent data and A/B/C arms:
   A primary, B rival, C control. The rival arm is mandatory where parameter
   compensation is plausible. Identifiability is reported per parameter as
   identifiable, weakly identifiable, non-identifiable or not assessed; a
   non-identifiable result is a legitimate outcome.
5. **Arbitrate claims with Partner's own policy, not cf-gate.** Claim checks
   reuse the evidence-gate *concepts* (frozen contract, same-condition arms,
   held-out data, structured outcome with artifact sha256, independent reviewer,
   hash-chained ledger) in a separate scientific policy with the verdict
   vocabulary `supported` / `challenged` / `inconclusive`. A final claim
   requires an independent human Review with `decision: accept`. Claims are
   written to separate hash-chained scientific ledgers, never to the RSI
   promotion/evolution ledger. No cf-gate, external verdict package or external
   evidence-gate adapter is read or written.
6. **Reuse the existing execution layer.** Simulation invocations run as Jobs
   and use Event Flows, the task graph, Job/task leases and fencing, background
   actions for long runs and the existing node-level checkpoint recovery.
   EventLedger terminal summaries are authoritative for execution; Run records
   reconcile to them; IterationReceipts remain best-effort and never evidence.
   No mid-solver checkpoint is promised in the MVP.
7. **Deliver in stages.** Stage 0 is this documentation. Stage 1 adds the
   library, adapters, kernel port, durable background run and the seven entity
   records without new flow definitions; it proves parameter traceability,
   reproducibility and receipt recovery. Stage 2 adds an additive internal
   `simulation_study` flow, the pre-registration/arbitration path and the human
   review gate. Stage 3 adds the HO branch, the HO-over-NH rival-arm claim and
   the 100-case validation. Every event/flow addition is separately approved and
   goes through the frozen-contract checks.

## Consequences

### Positive

- A discussion claim becomes an auditable chain: source quote → parameter →
  frozen model → run receipt → metric artifact → check → review → verdict.
- Reproducibility and identifiability become first-class, machine-checkable
  properties instead of prose.
- The scientific workbench reuses Partner's strongest runtime properties
  (durability, leases, recovery, receipts) and can host an external engine
  without absorbing its implementation.
- Claim arbitration is deterministic, fail-closed and human-gated; model prose
  cannot self-certify.
- Capability boundaries stay clean: `biomech_platform` and future DSH plugin
  surfaces can be reused elsewhere; Partner's runtime is not forked.
- RSI promotion and scientific claims remain separate, so neither ledger can be
  used to inflate the other.

### Costs and constraints

- Immutable records, pre-registration and human gates add ceremony and latency.
  That is deliberate: the workbench is for claims that need to be trusted.
- A separate scientific claim policy duplicates some deterministic checks that
  the evidence gate implements for promotion. This is accepted to avoid
  conflating scientific claims with code promotion; any shared helpers must be
  tested explicitly and must not share verdict state.
- Long simulations need the background action path, timeouts, resource limits
  and storage retention; runs are not free.
- A claim may honestly end `challenged` or `inconclusive`; users who expect a
  positive result every time will find this slower.
- Strong claims about cross-host bitwise reproducibility are not made. The
  design requires canonical output manifest equality in a pinned environment;
  the exact policy is an open question.
- At Stage 1, the claim/protocol stages are exercised through the capability and
  the scientific ledgers, not through a dedicated user-visible flow. Additive
  private flow/event definitions in Stage 2 need separate approval and
  re-freeze work.

## Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| Solver nondeterminism or environment drift | Pin version/container, seeds and environment; canonical manifest; test the real engine; state same-host vs cross-host limits |
| Engine/Partner version drift or silent defaults | Version in `solver_version` and the input manifest; adapter verifies the declared inputs and version |
| Scientific claim policy diverges from the RSI gate | Separate ledgers/policy, shared-helper tests, explicit no-cf-gate/no-promotion checks, code review |
| Parameter compensation misreported as identifiability | Mandatory rival arm where plausible, set-valued reporting, pre-registered criterion, human gate |
| Long runs, hangs or duplicate compute | Durable background action, deterministic idempotency key, timeouts, capacity admission, cancellation, content reuse |
| Crash between artifacts and receipt | Receipt-driven recovery, fail closed, deterministic dedupe, no finalization without a terminal EventLedger summary |
| Data license/PHI/IRB misuse | Explicit license gate, local-only restricted data, recorded ethics provenance, no raw data in commits, public-safe docs |
| LLM narrative overstates evidence | Deterministic checks, quote verification, model review auxiliary, mandatory human acceptance |
| Scope creep into autonomous paper production | No automatic report/paper; user-owned acceptance; no publication action |
| New events/flows disturb frozen contracts | Stage 1 adds none; Stage 2 additive, separately approved, with freeze/re-freeze checks |

## Out of scope for this decision

- implementing a solver, mesher or constitutive law in Partner;
- cf-gate integration or any external evidence-gate adapter;
- new user-visible navigation, page, route or second entry;
- a new runtime, database, cron or scheduler;
- edits to existing event/flow definitions in this change;
- automatic reports, papers or publication;
- clinical claims or any claim that the engine's physics is validated;
- using simulation claims as RSI promotions.

## Evidence and references

- Full design: [Simulation Embedding Design](../design/simulation-embedding-design-2026-12.md).
- Runtime contracts: [worker lease, heartbeat and recovery semantics](../interfaces/worker-lease-heartbeat.md),
  [event schema](../interfaces/event_schema.md), [capability seams](../interfaces/capability_seams.md),
  [evidence gate](../evolution/evidence-gate.md), [promotion gates](../evolution/gates.md).
- Scientific sources:
  [Guccione et al. 1991](https://doi.org/10.1115/1.2894084),
  [Holzapfel & Ogden 2009](https://doi.org/10.1098/rsta.2009.0091),
  [Lazarus et al. 2022 (BMM)](https://doi.org/10.1007/s10237-022-01571-8),
  [Lazarus et al. 2022 (JRSS-C)](https://doi.org/10.1111/rssc.12560),
  [ACDC / Bernard et al. 2018](https://doi.org/10.1109/TMI.2018.2837502).
- Related agent systems:
  [CytoBridge](https://doi.org/10.64898/2026.11.04.764438),
  [CytoBridge method predecessor](https://arxiv.org/abs/2505.11197),
  [CellCompass](https://doi.org/10.64898/2026.10.23.761350),
  [Biomni](https://doi.org/10.1126/science.adz4351).
- No code, tests, events, flow definitions, nav or catalog entries are added by
  this ADR change. Stage 1 evidence and tests will be recorded with that
  implementation.
