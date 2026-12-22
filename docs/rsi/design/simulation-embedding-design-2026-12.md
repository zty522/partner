---
id: rsi_design_simulation_embedding_2026_12
title: "Simulation Embedding Design: A Discussion-First Scientific Workbench"
tier: L2
authority: canonical
updated_at: 2026-12-22
owner: partner
tags: [rsi, design, simulation, workbench, biomechanics, reproducibility, identifiability, evidence]
schema_ref: ""
max_chars: 75000
---

# Simulation Embedding Design: A Discussion-First Scientific Workbench

> Status: design proposal, 2026-12-22. This change is documentation only: it adds
> no code, no events, no flow definitions, no navigation, no pages, and no runtime
> process. `biomech_platform` is the inner computational engine; Partner is the
> outer scientific research workbench. The decision record is
> [ADR 0124](../adr/0124-simulation-embedding-workbench.md).

This document is public-safe. It restates the intent of a December 2026 user
discussion in sanitised form and deliberately contains no conversation
transcript, private paths, internal hostnames, or user identities.

## 1. Summary

Partner runs durable jobs, event flows, leases, checkpoints and hash-linked
receipts. This design adds the missing *scientific workbench* layer: a question
asked in conversation becomes traceable parameter evidence, frozen model
specifications, reproducible runs, competing claims and human-reviewed verdicts.

- **Positioning.** `biomech_platform` computes; Partner conducts the inquiry and
  owns provenance, orchestration, arbitration and audit. The engine never imports
  Partner.
- **Discussion first.** A claim is raised in conversation, supported or
  challenged by evidence, and accepted or rejected by a human. Publishing a paper
  is not the terminal state; no report is generated unless the user asks.
- **Seven durable entities.** ParameterEvidence, DataAsset, ModelSpec, Run,
  Experiment, Claim+Verdict and Review, with field-level contracts and immutable
  revisions.
- **W0–W4 lifecycle.** Parameter evidence, prior modeling, model coupling and
  experiment design, inversion and prediction, validation and verdict, each with
  entry/exit criteria, artifacts, human gates and rollback.
- **Rival arms and identifiability.** Multiple parameter sets can produce similar
  wall motion, and adding conditions may not remove compensation. Claims carry an
  explicit A/B/C arm design and a parameter identifiability status.
- **Partner's own gates.** Claim arbitration reuses the *ideas* of the existing
  evidence gate (frozen contract, same-condition arms, held-out data, structured
  outcome, independent reviewer, hash chain) as a separate scientific policy. The
  suspended cf-gate is not integrated, the external evidence-gate adapter slot
  remains empty, and RSI promotion state is never written by simulation claims.
- **Runtime reuse.** Jobs, flows, task graphs, leases/fencing, background
  actions, node-level checkpoint recovery and EventLedger receipts keep their
  semantics: EventLedger is authoritative; IterationReceipts stay best-effort.

## 2. Problem, goal and positioning

### 2.1 Problem

A discussion-first agent can propose a simulation, but without a workbench
contract the result is prose. The user cannot easily tell:

1. which value of a material parameter was used, where it came from, and whether
   it applies to this object;
2. which mesh, fiber field, boundary condition, solver version and seed produced
   a run;
3. whether the same inputs give the same output;
4. whether a claimed improvement survives an equally plausible rival parameter
   set;
5. who reviewed the claim, on what independent data, and why the verdict is
   supported, challenged or inconclusive.

The workbench closes those gaps. It does not replace scientific judgement and
it does not turn Partner into an autonomous paper factory.

### 2.2 Goal

Given a discussion question and a computational capability, Partner can:

- register and verify parameter evidence, data assets and model specifications;
- run the engine reproducibly and record trustworthy execution receipts;
- define scientific experiments with explicit rival arms, metrics and
  pre-registered criteria;
- arbitrate a claim against independent data and a human gate;
- preserve every step, artifact and decision in auditable, hash-linked records.

### 2.3 Positioning

| Layer | Role | Owns | Must not own |
| --- | --- | --- | --- |
| User | Asks, scopes, approves, accepts or rejects | Scientific intent and the human gate | Silent delegation of acceptance |
| Partner outer workbench | Discussion, provenance, orchestration, arbitration, audit | Entities, event/flow execution, ledgers, receipts, reviews | Solver implementation, unstated numerical assumptions |
| `biomech_platform` inner engine | Numerical computation | Meshing, constitutive evaluation, solver, deterministic outputs | Jobs, leases, flows, claim verdicts, Partner state |
| DSH plugin / capability surfaces | Expose capabilities to an agent | Tools and capability descriptions | Durable scheduling, receipts, human gates |

The design is capability-first and execution-safe: a capability can be invoked by
Partner, but only Partner's execution layer decides whether a run is durable,
recoverable, auditable and accepted.

### 2.4 Non-goals

- No solver, mesher or constitutive-law implementation in this repository.
- No cf-gate integration, external verdict package, or external evidence-gate
  adapter.
- No new user-visible navigation, page, route, or a second user entry.
- No new runtime, database, cron or scheduler.
- No edits to existing event/flow definitions in this design change.
- No automatic paper or PDF production. A report is still an explicit user
  request in the existing flows.
- No claim that the engine's physics has been validated; the workbench records
  what was computed and what evidence supports a claim.

## 3. Related work and what we borrow

The design is informed by three 2026 systems, without treating any of them as a
template to copy.

- **CytoBridge** is computational machinery for learning cell-state dynamics
  and cell–cell interactions from snapshot data: the bioRxiv paper "Virtual
  dynamics of spatiotemporal single-cell interactions"
  ([DOI 10.64898/2026.11.04.764438](https://doi.org/10.64898/2026.11.04.764438))
  follows the method predecessor "Modeling Cell Dynamics and Interactions with
  Unbalanced Mean Field Schrödinger Bridge"
  ([arXiv:2505.11197](https://arxiv.org/abs/2505.11197)). It is the clearest
  example of the *inner-engine* category this design wants to host: a strong
  computational method should be usable without re-implementing Partner's
  runtime around it.
- **CellCompass** couples a scientific agent with an extensible dynamical engine;
  an author lecture abstract additionally reports a context-isolated reviewer for
  model construction and validation:
  "Building virtual cell dynamics that evolve with biological measurements"
  ([DOI 10.64898/2026.10.23.761350](https://doi.org/10.64898/2026.10.23.761350)).
  We borrow two ideas: the agent/engine split, and a reviewer that is
  context-isolated from the generator of a claim (reported at abstract/lecture
  level; the full provenance mechanics were not accessible).
- **Biomni** is a general-purpose biomedical agent that combines retrieval-
  augmented planning with code-based execution over a large action space:
  "Autonomous biomedical research with an artificial intelligence agent",
  *Science* 393(6813):eadz4351, 2026
  ([DOI 10.1126/science.adz4351](https://doi.org/10.1126/science.adz4351));
  predecessor bioRxiv (2025)
  ([DOI 10.1101/2025.05.30.656746](https://doi.org/10.1101/2025.05.30.656746)).
  We borrow human-curated action discovery and explicit resources, while keeping
  Partner's rule that a computed result only counts as evidence when it has a
  durable receipt, a verified artifact hash and an arbitration record.

What we do **not** borrow: autonomous, template-free production of papers;
treating model-generated code execution as self-authenticating evidence; and
replacing human scientific acceptance with a model's judgement. The parallel
simulation-literature brief
([Simulation embedding literature landscape](simulation-literature-2026-12.md))
records the source-level survey and distinguishes verified from reported claims.

## 4. Architecture

```
                         user
                          |
                    Partner conversation (only user entry)
                          |
   +---------------------- Partner outer workbench ----------------------+
   |  discussion / claims / evidence requests / human gates             |
   |  entities: ParameterEvidence DataAsset ModelSpec Run Experiment    |
   |            Claim+Verdict Review                                    |
   |  execution: Job -> EventFlow -> task graph -> worker               |
   |             lease + fencing + heartbeat + node checkpoint          |
   |             EventLedger receipts + scientific claim ledger         |
   +---------------------------------------------------------------------+
                          |
              capability seam / kernel port (frozen I/O contract)
                          |
   +---------------------- biomech_platform inner engine ----------------+
   |  meshing, constitutive evaluation, solver, deterministic outputs   |
   |  no Partner imports; no Partner state writes                       |
   +---------------------------------------------------------------------+
```

### 4.1 Capability layer versus execution layer

The capability layer answers "what can be computed?". The execution layer
answers "what actually happened, under whose authority, and with what proof?".
`biomech_platform`, and any future DSH plugin that exposes it, are capabilities.
Partner's Job/Event Flow/task-graph/lease/checkpoint/receipt machinery is the
execution layer. A capability may return results and logs; it may not create
Jobs, change lease ownership, write EventLedger summaries, or set a claim
verdict.

### 4.2 Single-direction dependency

- Partner depends on a small **engine contract**: a frozen input manifest and
  deterministic output manifest. The contract is versioned and validated before
  every run.
- The engine has no import, network callback, or file dependency on Partner. It
  can be used by another workbench.
- The adapter that launches the engine belongs to Partner; the engine never
  writes Partner state. All engine writes are confined to the run directory.
- No layering inversion is allowed for convenience (for example, an engine
  script writing a claim record). If a loop needs "engine → Partner", it is
  expressed as Partner collecting an engine result, not as the engine calling
  Partner.

### 4.3 No cf-gate

The cf-gate integration is suspended for this version. Consequently:

- no cf-gate package, path, CLI or verdict rule is imported or wired;
- `partner/evolution/evidence_gate_adapter.py` stays on the empty-slot contract:
  `gate_available()` is false and an unavailable adapter yields `inconclusive`,
  never a locally invented promotion verdict;
- claim arbitration is a **separate scientific policy**, not a promotion gate.
  It can reuse deterministic evidence concepts and the structured outcome
  helper, but it never emits `promotion.verdict`, never writes
  `state/evidence_gate/`, and never changes RSI promotion or evolution state;
- the existing evidence-gate component remains the promotion gate for RSI
  experiments. A scientific claim being "supported" is not a code promotion and
  must not be counted as one.

## 5. Entity contracts

### 5.1 Common rules

- Every record carries `schema_version: 1`, a stable `id`, and `created_at` in
  UTC. Records are immutable. A correction creates a new id that references the
  old one (`supersedes`/`superseded_by`); history is never overwritten.
- References are workspace-relative ids or paths. Absolute private paths,
  internal hostnames, usernames and secrets must not appear in committed public
  artifacts; runtime logs are not public documents.
- Every reference that influences a run is resolved and hashed into the
  `input_manifest` before the run is launched.
- Empty, unknown or unverified fields fail closed. "Missing" never becomes
  "supported".

### 5.2 ParameterEvidence

Purpose: one numerical parameter value with its provenance, applicability and
known identifiability limits.

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `id` | string | yes | Stable id (`pe_<hash8>`) |
| `symbol` | string | yes | Parameter symbol, e.g. `C`, `a`, `a_f` |
| `value` | number | yes | Reported value |
| `unit` | string | yes | Unit, e.g. `kPa` |
| `uncertainty` | object | no | `{kind, low, high, note}`; `kind` is `none`, `sd`, `ci95`, `range` |
| `object` | string | yes | Organ/object, e.g. `left_ventricle`, `myocardium` |
| `material_model` | string | yes | Constitutive law, e.g. `neohookean`, `guccione`, `holzapfel_ogden` |
| `source` | object | yes | `{doi, url, table, page, quote}`; DOI or URL plus table/page/quote where the source has one |
| `source_kind` | enum | yes | `literature`, `in_vitro`, `in_vivo`, `registry`, `derived`, `synthetic`, `assumed` |
| `verification` | enum | yes | `unverified`, `source_quoted`, `independently_verified` |
| `applicability` | object | yes | `{species, region, regime, conditions, notes}` |
| `identifiability_note` | string | yes | What is known about uniqueness/compensation; may say `not assessed`, but never be blank |
| `review_refs` | array | no | Review ids |
| `supersedes` | string | no | Previous evidence id, if any |

Verification rules:

- `source_quoted` requires a DOI or URL, a locator (table/page/section), and a
  short verbatim quote or reported table entry.
- `independently_verified` additionally requires a Review by a reviewer that is
  not the record's generator.
- A value with `source_kind: assumed` or `verification: unverified` may be
  recorded but cannot be the sole evidence for a free parameter in an accepted
  W0 set.
- The literature shorthand that only a subset of the eight Holzapfel–Ogden
  parameters is identifiable must be verified against the cited paper (which
  observable, which parameters, in-vitro or in-vivo) before it is copied into
  `identifiability_note`. A short claim in a discussion is not a source.

### 5.3 DataAsset

Purpose: a byte-addressable input, observation or validation dataset with
license and provenance.

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `id` | string | yes | Stable id (`da_<hash8>`) |
| `path` | string | yes | Workspace-relative path to an immutable file |
| `sha256` | string | yes | 64-hex lowercase hash of that file |
| `bytes` | integer | yes | Size in bytes |
| `license` | string | yes | SPDX identifier or an explicit restricted/terms label; unknown is not allowed |
| `license_terms_ref` | string | no | Where the obtained terms are recorded (no secrets) |
| `source` | object | yes | `{doi, url, accession, description, acquired_at}` |
| `object` | string | yes | Object the asset describes |
| `kind` | enum | yes | `mesh`, `fiber_field`, `cine_mri`, `segmentation`, `derived_mesh`, `synthetic_observable`, `parameter_table`, `manifest`, `other` |
| `modality` | string | yes | Imaging/modality or `synthetic`/`tabular` |
| `role` | enum | yes | `model_input`, `observable`, `validation`, `synthetic_truth`, `control` |
| `members` | array | no | For a manifest asset, `[{path, sha256}]` |
| `provenance` | object | no | Processing notes, derivation run ref, license caveats |

Rules: the license is an explicit gate, not a note. A dataset with an unknown or
missing license is refused. Restricted datasets stay in the workspace; public
documents and commits contain neither the bytes nor private locators. ACDC is
de-identified human imaging distributed under the challenge's access terms
(citation: Bernard et al., *IEEE TMI* 37(11):2514–2525, 2018,
[DOI 10.1109/TMI.2018.2837502](https://doi.org/10.1109/TMI.2018.2837502);
data site: [ACDC](https://www.creatis.insa-lyon.fr/Challenge/acdc/)). The actual
terms obtained and the ethics/IRB provenance must be recorded; "de-identified"
is not a redistribution licence.

### 5.4 ModelSpec

Purpose: the frozen, fully specified model that a run executes.

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `id` | string | yes | Stable id (`ms_<hash8>`) |
| `object` | string | yes | Object, e.g. one ACDC left ventricle |
| `constitutive` | object | yes | `{model, parameters: {symbol: ParameterEvidence id}, equations_ref}` |
| `mesh_ref` | string | yes | DataAsset id of the mesh |
| `fiber_field` | object | yes | `{kind, spec, data_asset_ref}`; a rule-based field is a declared assumption |
| `active_tension` | object | yes | `{enabled, model, parameter_refs}` |
| `boundary` | object | yes | Constraints, e.g. base fixation and cavity boundary |
| `loading` | object | yes | Pressure/load/activation protocol with units |
| `solver` | string | yes | Solver identity |
| `solver_version` | string | yes | Exact version/commit/container digest |
| `seed` | integer | yes | Deterministic seed, even if the solver is deterministic |
| `input_manifest` | object | yes | Sorted file list with hashes and `manifest_sha256` |
| `numerical_assumptions` | array | no | Declared fixed constants and tolerances not tied to ParameterEvidence |
| `supersedes` | string | no | Previous ModelSpec id |

Rules: free material parameters are ParameterEvidence references. A literal
number in `constitutive.parameters` is allowed only if the W0 traceability report
marks it as a fixed numerical assumption (for example a bulk-modulus penalty),
never as an unregistered free parameter. The engine version and seed are part of
the input manifest. Any change to geometry, fiber field, constitutive law,
boundary condition, load, solver, version or seed creates a new ModelSpec.

### 5.5 Run

Purpose: one execution of one ModelSpec on one host at one time.

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `run_id` | string | yes | Stable id; unique per invocation |
| `model_spec_ref` | string | yes | Frozen ModelSpec id |
| `host` | string | yes (runtime) | Pseudonymous host label; omitted or redacted in public exports |
| `start`, `end` | ISO 8601 | yes | UTC times |
| `exit_code` | integer | yes | Process exit code |
| `input_hashes` | object | yes | Path-to-hash map plus `manifest_sha256` |
| `output_hashes` | object | yes | Deterministic output paths to hashes |
| `logs` | array | yes | `[{path, sha256}]`; logs are not scientific evidence |
| `reproducible` | boolean | yes | True only after an independent second run matches on the canonical output manifest |
| `result_manifest_sha256` | string | yes | Hash of the canonical result manifest used for reproduction checks |
| `status` | enum | yes | `completed`, `failed`, `cancelled`, `stale` |
| `job_id`, `flow_id`, `event_id` | string | yes | Execution references |
| `attempt` | integer | yes | Attempt number for this model spec/arm |
| `output_hash` | string | yes | EventLedger terminal summary `output_hash` |
| `reproduction_of` | string | no | Run id compared for reproducibility |
| `cancelled_reason` | string | no | Reason for cancellation/staleness |

`reproducible` refers to the **canonical output manifest**, not to byte
equality of logs or metadata. The manifest is a sorted JSON of deterministic
metrics and artifact hashes, excluding run id, host, wall-clock times and logs.
The EventLedger `output_hash` is a different value: it binds the Event summary
to the Event output dictionary and can differ between two invocations because
the dictionary contains run-specific fields. Both values are recorded and
neither is substituted for the other.

### 5.6 Experiment

Purpose: the pre-registered comparison of arms and data for one question.

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `id` | string | yes | Stable id (`ex_<hash8>`) |
| `object` | string | yes | Object under study |
| `question` | string | yes | The scientific question in plain language |
| `quantity_classes` | array | yes | Six classes, each with `{class, role, source_refs, note}` |
| `arms` | object | yes | `A`, `B`, `C`, each with `{role, model_spec_ref or arm_config, description}` |
| `metric` | object | yes | `{name, definition, unit, value_path, direction}` |
| `protocol` | object | yes | Fitting/prediction protocol, frames/cases, solver settings, seeds, preprocessing |
| `data_pairs` | array | yes | `[{class, observable_ref, prediction_ref, case_ref, frame_or_condition, tolerance}]` |
| `identifiability_goal` | object | yes | `{parameters, method, threshold, decision_rule}` |
| `independent_data_refs` | array | yes | DataAssets frozen before W3 fitting/prediction |
| `pre_registration` | object | yes | `{claim_id, frozen_at, criterion_sha256, approved_review_ref}` |
| `supersedes` | string | no | Previous experiment version |

The six quantity classes are: `geometry`, `fiber_architecture`,
`material_parameters`, `boundary_and_load`, `kinematics`, `internal_fields`.
If a class is not applicable, it is recorded as not applicable with a reason;
it is not silently omitted. This vocabulary is a design proposal to be confirmed
against the user's original discussion (see open questions).

Arms are roles, not just labels:

- **A — primary.** The model/parameter hypothesis under test.
- **B — rival.** A scientifically plausible alternative parameter set or an
  equivalent load scaling, chosen to test compensation.
- **C — control.** The reference/control condition that calibrates the metric and
  the noise floor (for example the synthetic ground-truth forward arm, or the
  baseline model under the same protocol).

A and B must execute on the same data pairs, same protocol, same solver
version and same seeds; only the declared arm variable differs.

### 5.7 Claim + Verdict

Purpose: a scientific statement and its evidence-grounded disposition.

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `id` | string | yes | Stable id (`clm_<hash8>`) |
| `statement` | string | yes | Falsifiable claim raised in the discussion |
| `discussion_ref` | string | yes | Job/session reference where the claim arose |
| `pre_registered` | object | yes | Frozen criterion, arms, metric and independent data references with hashes |
| `arms` | object | yes | A/B/C references copied from the Experiment |
| `evidence` | array | yes | `[{path, sha256, run_id, event_id, output_hash}]` |
| `identifiability` | object | yes | `{status, rival_arm_ref, method, note}` — competition status for the claimed parameters |
| `verdict` | enum | yes | `supported`, `challenged`, `inconclusive` |
| `confidence` | enum | yes | `high`, `medium`, `low` |
| `checks` | array | yes | Deterministic checks with `{name, status: pass/fail/missing, reason, details}` |
| `reviewer` | array | yes | Review ids; a final claim needs an independent human acceptance |
| `status` | enum | yes | `draft`, `pre_registered`, `running`, `verdict_proposed`, `final`, `withdrawn` |
| `generated_by` | object | yes | `{kind, provider, model, fingerprint}` for the claim's author |
| `created_at`, `finalized_at` | ISO 8601 | yes/no | UTC times |
| `withdrawn_reason` | string | no | Required if withdrawn |

Claim verdict rules:

- Any failed deterministic check makes the verdict `challenged`; only missing
  evidence makes it `inconclusive`; all checks passing yields `supported`.
- A verdict is not final until an independent human Review with
  `decision: accept` exists. A model-authored review alone can never finalize a
  claim.
- Confidence is derived from the check results, not from free-form model prose:
  `high` requires all checks pass, independent validation data, reproducibility
  of the executed arms and a human acceptance; `medium` requires all checks pass
  with a human acceptance but at least one non-critical reproducibility/metadata
  gap; `low` covers provisional or challenged/inconclusive outcomes.
- Every claim records an `identifiability` object. A claim about a parameter's
  identifiability must state its competition status and rival arm; a supported
  claim that does not exclude a matching rival is not final.
- The claim contract borrows the structure of the evidence-gate contract (same
  condition arms, held-out data, structured outcome, independent reviewer,
  evidence sha256, hash-chained ledger) but uses the scientific verdict
  vocabulary above. It is never written as a promotion verdict.

### 5.8 Review

Purpose: a durable decision on a target entity.

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `id` | string | yes | Stable id (`rev_<hash8>`) |
| `target_type` | enum | yes | `parameter_evidence`, `data_asset`, `model_spec`, `run`, `experiment`, `claim`, `claim_verdict` |
| `target_ref` | string | yes | Id of the target |
| `reviewer` | object | yes | `{kind, identity, provider, model, independent_of}`; `kind` is `human`, `model`, `rules` or `workflow` |
| `decision` | enum | yes | `accept`, `request_changes`, `reject`, `defer` |
| `comment` | string | yes | Reason; may be short but must exist |
| `time` | ISO 8601 | yes | UTC time |
| `target_sha256` | string | yes | Hash of the reviewed record |

Rules: a human review is written only through a user-side action. An agent or
model can create a model/rules review, but it cannot claim a human identity.
Review records are append-only. `request_changes` and `reject` block
finalization; `defer` leaves the target open. The human gate for a claim is an
independent Review, not a partner message or a flow event's `requires_human`
flag alone.

## 6. Persistence: durable versus derived

```
<workspace>/sim/
  parameter_evidence/<id>.json
  data_assets/<id>.json
  model_specs/<id>.json
  experiments/<id>.json
  runs/<run_id>/run.json
  runs/<run_id>/inputs/...
  runs/<run_id>/outputs/...
  runs/<run_id>/logs/...
  claims/<id>.json
  reviews/<id>.json
  ledgers/claims.jsonl      # append-only, hash-chained claim/verdict records
  ledgers/reviews.jsonl     # append-only, hash-chained review records
<workspace>/state/
  event_fabric/...          # existing EventLedger: authoritative execution facts
  event_flows/<flow_id>.json# existing Flow progress
  event_runtime/background/ # existing durable background action protocol
  simulation/cache/         # derived, rebuildable indexes/caches
```

| Item | Location | Authority |
| --- | --- | --- |
| Entity definitions | `sim/<kind>/<id>.json` | Durable, immutable scientific definitions |
| Run artifacts, manifests and Run records | `sim/runs/<run_id>/` | Computed files; hashes recorded in the Run |
| Run execution receipt | EventLedger terminal summary | Authoritative: `event_id`, artifacts and `output_hash` |
| Flow progress, Job/task leases, background state | existing `state/event_fabric`, `state/event_flows`, task graph, `state/event_runtime/background` | Runtime ownership and recovery; not scientific truth |
| Claim/verdict and review ledgers | `sim/ledgers/claims.jsonl`, `sim/ledgers/reviews.jsonl` | Authoritative for scientific claims/verdicts/reviews |
| Indexes/caches, IterationReceipt | `state/simulation/cache/`; existing best-effort projection | Derived/best-effort; never arbitration evidence |
| RSI promotion/evolution state | existing evolution paths | Never written by this workbench |

If a Run record disagrees with the EventLedger terminal summary, the EventLedger
wins and the Run is marked inconsistent; if a claim ledger record disagrees with
the stored claim file, the ledger is authoritative and the file is rebuilt from
it. A claim cannot be finalized from files whose terminal EventLedger summaries
are missing. Recovered engine completion markers (a valid result receipt with
matching input/output hashes) may be used to settle an interrupted node, but the
settlement itself must be committed through the normal EventLedger completion
path before it becomes evidence.

The scientific claim ledger is deliberately separate from
`share/mind/governance/evolution_events.jsonl` and from the evidence-gate ledger.
Project work and Partner evolution are separate ledgers; neither may count as
the other.

## 7. W0–W4 lifecycle

| Stage | Goal | Entry | Main work | Exit criteria | Human gate |
| --- | --- | --- | --- | --- | --- |
| **W0** Parameter evidence | Make every number traceable | Question, candidate sources, data access | Retrieve sources, register DataAssets and ParameterEvidence, verify quotes/hashes, record applicability and identifiability notes, resolve conflicts | Every free parameter has source-quoted evidence; licenses explicit; traceability report 100%; conflicts recorded; evidence set accepted | **G0** parameter/data acceptance |
| **W1** Prior modeling | Build a frozen prior model | W0 accepted; geometry/fiber data; solver available | Choose constitutive law and components; assemble ModelSpec and input manifest; run the prior forward model; verify reproducibility and sanity | ModelSpec frozen; prior run completed with receipts; two same-input runs match canonical output hash; no unregistered input; reproducibility recorded | **G1** scope/cost approval when outside pre-agreed budget |
| **W2** Model coupling and experiment design | Freeze a fair comparison before results | W1; candidate data pairs; identifiability goal | Couple components (for example active tension/load); define A/B/C arms; register metric, criterion, protocol and independent data | Experiment pre-registered; arms controlled; independent data frozen and hashed; criterion immutable; human approval recorded | **G2** pre-registration approval |
| **W3** Inversion and prediction | Produce evidence without moving goalposts | W2 accepted | Run A/B/C; fit/estimate as pre-registered; predict; perform identifiability analysis; compute metrics; verify reproducibility | All arms complete with receipts; metrics read from declared artifacts; identifiability report; no post-hoc criterion change; challenger/rival analysis present | **G3** optional approval for extra cost/risk |
| **W4** Validation and verdict | Decide the claim honestly | W3; independent data; independent reviewer | Validate on frozen independent data; run deterministic arbitration; obtain independent model/rules review; obtain human review | Verdict recorded with checks and confidence; human accept/reject recorded; claim final or withdrawn/open with reason | **G4** verdict acceptance |

### 7.1 Stage details

**W0.** Record source verbatim (DOI/URL, table/page, short quote), applicability,
uncertainty and identifiability notes separately from the value. Conflicting
values stay side by side and block the stage until a human resolves or accepts
the evidence set.

**W1.** Select and freeze the constitutive law, boundary conditions, loading,
mesh and fiber field; run the prior forward model. Prior simulations are
scientific artifacts, not claims. A model change creates a new ModelSpec. Exit
requires two independent invocations of the frozen manifest to produce the same
canonical output manifest and the run to match what the manifest declares (no
silent engine defaults).

**W2.** This is where fairness is frozen: question, six quantity classes, A/B/C
arms, metric, protocol, data pairs, identifiability goal and independent
validation data. The human approves pre-registration. After results exist the
criterion cannot be tuned; a new criterion is a new claim/experiment.

**W3.** Arms run under the frozen protocol. Metrics are read from declared
artifacts by a deterministic reader, not copied from narrative. Report the
identifiability result as a set or status (profile likelihood, multi-start
equivalence, sensitivity or a constructive rival), not only a best-fit point.
Failed or non-converged runs remain recorded; after bounded retries the stage may
end `inconclusive`.

**W4.** Validate on the frozen independent data, run deterministic checks, take
an independent review and ask the human to accept, request changes or reject.
`challenged` and `inconclusive` are legitimate endings. If leakage is found, the
claim is withdrawn and a new frozen validation set is required.

### 7.2 Failure and rollback

- Never delete a failed entity, run or ledger record. Mark it and create a new
  revision. Rollback means pointing the next stage back to an earlier frozen
  entity and recording the supersession, not rewriting history.
- A failed W1 run is retained. A corrected ModelSpec is a new id; the failed run
  remains evidence that the original inputs failed.
- A post-W2 criterion change requires a new Experiment/Claim; the old one keeps
  its frozen criterion and may remain open or be withdrawn.
- A lost lease cancels the current work and leaves no accepted result. An
  orphaned engine attempt is marked stale/orphaned and cannot be cited by a
  finalized claim.
- A corrupted or missing artifact fails hash verification and makes the claim
  inconclusive; the artifact is never silently regenerated.
- A human `request_changes` or `reject` decision reopens or blocks the target;
  it does not erase the target's evidence.

## 8. Discussion-first loop and claim arbitration

### 8.1 Participants and roles

- **User** — asks the question, sets scope, approves parameter evidence and
  pre-registration, and owns the final review decision.
- **Partner** — retrieves sources, proposes claims and arms, freezes contracts,
  launches runs, summarises evidence, reports uncertainty, and records the
  deterministic arbitration. Partner never self-approves.
- **Engine** — computes under the frozen contract. It does not argue for a
  claim.
- **Independent reviewer** — a model, ruleset or human whose context and source
  are independent of the claim generator. The independent review is auxiliary
  until the human gate accepts.
- **Human reviewer** — the final gate. The user can accept, request changes,
  reject or defer.

There is no eighth entity for a "discussion". The existing conversation log,
Job/session references and Claim records are the durable discussion record. The
existing per-item discussion store (`share/review/discussions`) is a useful
precedent for append-only threads, but this design does not require a new
thread store or a new page.

### 8.2 The loop

```
question
  -> claim draft (statement, arms, metric, criterion, independent data)
  -> evidence requests (W0 parameters/data, W1 model, W2 protocol)
  -> human pre-registration gate
  -> simulation runs (A/B/C) -> artifact hashes -> EventLedger receipts
  -> deterministic claim checks -> independent review
  -> human review: accept / request changes / reject / defer
  -> verdict (supported / challenged / inconclusive) or new claim
```

In conversation, Partner must separate: what was actually executed and has a
receipt, what is a proposal, and what remains missing. A single run never
supports a claim by itself. A supported claim always states its arms, metric,
independent data, reproducibility status, human reviewer and confidence rule.

### 8.3 Claim arbitration contract

A claim's pre-registration freezes: statement, A/B/C refs, metric definition and
value path, criterion (with a margin where relevant), protocol, independent data
refs and the decision rule. Arbitration then performs deterministic checks:

1. **Pre-registration.** Criterion and independent-data hashes existed before
   the W3 runs and the pre-registration review is recorded.
2. **Evidence presence.** Every declared artifact exists and its sha256 matches
   the Run and the claim.
3. **Arm completeness and control.** A, B and C all executed with
   `exit_code == 0` under the same protocol, solver version, seeds and input
   manifest except for the declared arm variable.
4. **Independent data and structured outcome.** Validation data were frozen and
   not used for fitting; the metric is read from the declared artifact through
   the structured outcome contract (metric/predicted/criterion/actual/artifact
   plus sha256 and value-path validation). Model narrative is auxiliary.
5. **Reproducibility and rival arm.** Critical arms have a matching canonical
   output manifest, or the missing reproduction is reported and confidence is
   capped. The rival arm is included in the check and identifiability report; a
   rival that matches the primary arm within the pre-registered margin is a
   constructive non-identifiability witness.
6. **Reviewer, ledger and separation.** The reviewing model/ruleset is not the
   claim generator or the same provider/model source; the human review is
   independent by role. Claim/review hash chains verify, a terminal EventLedger
   summary exists, and no cf-gate, external verdict package or RSI promotion
   state is read or written.

Verdict mapping: any failed check → `challenged`; otherwise any missing
evidence → `inconclusive`; otherwise `supported`. The verdict stays
`verdict_proposed` until an independent human acceptance exists; deterministic
checks never read model justification.

This reuses the evidence-gate *contract idea* without integrating the gate: the
same condition, held-out, structured-outcome, reviewer-independence and
hash-chain concepts live in Partner's own scientific policy and claim ledger.
RSI promotion continues to use the existing promotion gate and a separate ledger.

### 8.4 Example (illustrative, not a transcript)

The user asks whether a two-parameter passive fit can be trusted when another
parameter set reproduces the same wall motion. Partner proposes a pre-registered
identifiability claim with W0 evidence, one ACDC case, a synthetic truth, A/B/C
arms and a held-out-frame criterion. After the user approves pre-registration,
Partner runs the arms, shows canonical output hashes and the check table, records
an independent review and offers a proposed verdict. The user accepts, requests
changes or rejects. The discussion ends in a recorded verdict, not an
automatically generated paper.

## 9. Rival arms, parameter compensation and identifiability reporting

### 9.1 Why this is mandatory

A passive myocardial model can fit similar wall motion with different parameter
sets. Adding loading or geometric conditions can reduce but not necessarily
remove this compensation. A workbench that reports only the best-fit point
would manufacture confidence. Therefore:

- every substantive scientific claim names a rival arm B;
- the rival is defined before validation results are seen;
- the identifiability goal is a required Experiment field;
- a non-identifiable result is a legitimate, reportable outcome;
- the claim's wording must match the evidence (a fit improvement is not a
  uniqueness claim).

### 9.2 Arm semantics

For a fit-improvement claim, the canonical arms are:

- **A — primary hypothesis.** e.g. the HO model with the reference evidence set.
- **B — rival parameterisation.** an alternative HO parameter set or an
  equivalent load scaling, chosen as a plausible competing explanation.
- **C — baseline/control.** e.g. the NH model under the same protocol, or a
  ground-truth/noise-floor control when the data are synthetic.

A and B use the same data pairs, frames/conditions, preprocessing, solver
version and seed schedule. The only difference is the arm's declared variable.
C anchors the comparison and helps distinguish a real improvement from a noise
or metric artefact.

### 9.3 The pre-registered HO-over-NH claim

The discussion target claim is: *"Is the HO-over-NH fit improvement insensitive
to rival parameters?"* The design freezes it as a claim contract with:

- **Claim:** the HO model's held-out fit improvement over NH is robust to a
  plausible rival HO parameterisation (or equivalent load scaling).
- **A:** HO with the reference parameter evidence.
- **B:** HO with the rival parameter set / load scaling.
- **C:** NH baseline under the same protocol.
- **Independent data:** held-out cases or frames not used to select either HO
  parameter set.
- **Criterion:** the HO-over-NH improvement must exceed the pre-registered
  margin and exceed the A–B rival spread; the exact op/margin and metric are
  frozen in W2.
- **Verdict:** if A improves over C but B matches A's improvement, the
  "improvement" is real as a fit but the *parameter interpretation* is not
  robust; the claim as stated is `challenged` (or `inconclusive` if evidence is
  missing). This is the intended outcome of testing for compensation.

The claim is a design target. Executing it requires the HO constitutive branch
and its parameter evidence. The MVP infrastructure acceptance uses a synthetic
NH claim (see §11) so that W0–W4 and arbitration are proven before HO is in
scope. If the user/lead want this claim executed in the MVP, the HO branch is an
MVP dependency and the MVP scope expands accordingly.

### 9.4 Identifiable-parameter reporting

For each parameter in the experiment, W0/W3/W4 produce a status and evidence:

- `identifiable` — the declared observable and method support a bounded estimate
  under the declared assumptions;
- `weakly_identifiable` — the estimate is sensitive to assumptions/data, with a
  reported interval or set;
- `non_identifiable` — distinct parameter sets match the observable within the
  pre-registered margin (a constructive rival witnesses this);
- `not_assessed` — no identifiability analysis was done; the claim reports this
  gap and cannot claim uniqueness.

The report includes the method (sensitivity, profile likelihood, multi-start
equivalence, posterior/practical identifiability, or rival-arm construction),
the observable and conditions used, the resulting set/interval when available,
and the rival arm's metric. It never converts a best-fit value into a unique
estimate without evidence. The workbench must state explicitly which parameter
is being claimed and which is only assumed.

## 10. Runtime integration: events, flows, jobs and recovery

### 10.1 What is reused

- The single user entry and its chat/Job pipeline; no new route or page.
- Job execution, Event Flow state and the EventLedger
  ([event schema](../interfaces/event_schema.md)).
- Worker leases, fencing, heartbeat and node-level checkpoint recovery
  ([worker lease and heartbeat semantics](../interfaces/worker-lease-heartbeat.md)).
- Durable background actions (`state/event_runtime/background/`) for
  long-running engine execution; the worker already consumes a terminal
  background result and completes the corresponding node.
- Artifact registration, session logs, presentation/compose/send nodes and
  `requires_human` blocker handling.
- `project_iteration` and `research_brief` for conversation-driven planning and
  local evidence, and `active_learning.source_retrieve` for literature/URL
  retrieval ([research brief interface](../interfaces/research_brief.md)). The
  parallel 2026-12-22 external-research workstream
  ([research-external interface](../interfaces/research-external.md)) can supply
  W0 source metadata; it does not replace quote/verification checks.
- The structured outcome helper
  (`partner.evolution.outcome_gate.outcome_gate`) for metric/artifact checks,
  and the deterministic evidence-gate *principles* in
  [evidence gate](../evolution/evidence-gate.md) and
  [promotion gates](../evolution/gates.md).
- The capability seam pattern: a new kernel port/provider for simulation bound
  at composition root; kernel and flows do not import the engine adapter directly
  ([capability seams](../interfaces/capability_seams.md)).

### 10.2 What is new (proposed, not in this change)

- `partner/simulation/`: entity validators, immutable store, hash-chained
  claim/review ledgers, engine contract and adapter.
- A `simulation` kernel port/provider, bound at boot.
- A `simulation_run` operation for durable background execution (an additive
  background-runner extension or an adapter using the same task-directory
  protocol).
- Additive event types such as `simulation.prepare`, `simulation.run` and
  `simulation.arbitrate`, plus an internal `simulation_study` flow for the
  W0–W4 pre-registration/human-gate sequence (Stage 2, approved separately).
- A user-only review writer for the human gate; not an agent-schedulable event.
- An optional derived cache under `state/simulation/cache/`.

Stage 1 (MVP infrastructure) needs no new flow definitions: the existing
conversation flow invokes the capability through the existing action path and
the run executes as a durable background action. Stage 2 adds the internal
pre-registration/arbitration flow. Any new event or flow definition is a
separate change with catalog/frozen-contract checks; this design modifies none.

### 10.3 Job, lease, fencing and idempotency

- A simulation invocation attaches to one Job and Event Flow. The Job's per-Job
  lease owner, expiry and fencing token are authoritative for who may drive the
  node; the task-graph lease is a scheduling mirror, not a second execution
  authority.
- The background action key is deterministic:
  `action_<sha256(job_flow_node + experiment_id + arm + manifest_sha256)[:24]>`.
  Submitting the same frozen work returns the existing task. The node's event can
  be replayed safely if declared idempotent and the adapter reuses an existing
  run.
- Two independent invocations for reproducibility use *different* run
  directories/attempts but the same frozen manifest. The content-addressed cache
  is keyed by manifest; a cached result is citable only if its own ledger/receipt
  proves that run executed.
- Engine processes are confined to the run directory and are cancellable. A
  killed engine leaves partial outputs that are explicitly not success. A stale
  worker or expired lease cannot make its output the accepted run.
- The engine has no scheduler of its own in this design: Partner submits it,
  waits without busy polling and collects the terminal receipt.

### 10.4 Crash recovery at node granularity

Recovery follows the existing `run_job_checkpoint` order (implemented in
`partner/runtime/worker_checkpoint.py`, with the task-graph/lease helpers in
`partner/runtime/worker_taskgraph.py`): a waiting background action whose task
is terminal is projected and completed first; then a terminal ledger summary for
a ready node settles it; then an existing `node_outputs` entry is projected; an
interrupted non-idempotent event with no result is blocked rather than replayed.
For simulation:

- if the worker dies while the engine runs, the durable action continues; a
  recovered worker inspects the task directory and waits for its terminal
  result;
- if the worker dies after artifacts exist but before the node summary, a valid
  engine completion receipt with matching input/output hashes can settle the
  node through the normal completion path; the EventLedger summary is written
  there, and only then is the Run citable;
- if the process dies before a valid completion receipt, the attempt is failed or
  stale. A retry uses the same frozen input and a new attempt; a partial
  submission is never success;
- duplicate completion is deduplicated by deterministic identity before the
  claim ledger is written;
- no mid-solver checkpoint is promised. Checkpointing is node-level and
  run-level from frozen inputs, not inside the solver.

### 10.5 Receipts: authoritative versus best-effort

The EventLedger terminal summary is the authoritative execution receipt. It
carries the Event id, artifacts, evidence refs, input hash and `output_hash`.
The scientific Run record is a projection that must reconcile with it. The
IterationReceipt is a best-effort user-facing projection and is never evidence
for a claim. A missing or mismatching terminal summary makes arbitration fail
closed.

The claim/verdict and review ledgers are separate hash-chained append-only
streams. Writes use a file lock and deterministic record identities; a replay
checks for an existing identical record before appending. Their chain is
verified when a verdict is finalized. They are not the RSI evolution ledger.

## 11. MVP: cardiac mechanics on one ACDC case

### 11.1 Scope

MVP proves the workbench infrastructure and one complete arbitration, not the
full scientific program.

- Engine: existing NH passive myocardial forward capability. No solver is
  implemented in Partner.
- Data: one ACDC case from the 100 labelled training cases, with the actual
  access terms and de-identification/ethics provenance recorded. ACDC supplies
  imaging and labels, not ground-truth mechanics; it is a data asset, not a
  simulation validator. The raw data stay in the workspace and are never
  committed.
- Model: one frozen passive ModelSpec with one mesh/grid derived from that case
  and an explicitly declared fiber field, boundary condition, load and solver
  version.
- Runs: two independent invocations of the same frozen input manifest, with
  matching canonical output-manifest hashes; each Run also retains its own
  EventLedger `output_hash`, which is a different value and is not substituted.
- Claim: one synthetic-ground-truth identifiability/compensation arbitration
  using A/B/C arms, held-out synthetic frames, a deterministic verdict and a
  human Review.
- Outcome: accepted MVP includes traceability, reproducibility, an arbitrated
  claim and a recorded review. It does not require a positive scientific claim.

### 11.2 Parameter evidence candidates (W0)

1. **Guccione passive stiffness.** Guccione, McCulloch and Waldman, "Passive
   Material Properties of Intact Ventricular Myocardium Determined From a
   Cylindrical Model", *J. Biomech. Eng.* 113(1):42–55, 1991
   ([DOI 10.1115/1.2894084](https://doi.org/10.1115/1.2894084)). The
   widely used normal-myocardium value `C = 0.876 kPa` is our first candidate
   entry. `source_kind: literature`, `verification: source_quoted`,
   `applicability` must state the species/region/loading limitations of the
   cylindrical canine study, and the `identifiability_note` must say this is a
   literature default, not an in-vivo estimate for the ACDC case. The original
   table/page and a short quote must be recorded; do not retain only the number.
2. **Holzapfel–Ogden parameters.** Holzapfel and Ogden, "Constitutive modelling
   of passive myocardium: a structurally based framework for material
   characterization", *Phil. Trans. R. Soc. A* 367(1902):3445–3475, 2009
   ([DOI 10.1098/rsta.2009.0091](https://doi.org/10.1098/rsta.2009.0091)).
   Table 1 reports the eight material parameters in vitro (`a`, `b`, `a_f`,
   `b_f`, `a_s`, `b_s`, `a_fs`, `b_fs`). Each value used by the HO branch gets
   its own ParameterEvidence with the table/page/quote; `source_kind` is
   `in_vitro`. These are prerequisites for the HO-over-NH claim.
3. **Identifiability caution.** Lazarus, Dalton, Husmeier and Gao, "Sensitivity
   analysis and inverse uncertainty quantification for the left ventricular
   passive mechanics", *Biomech. Model. Mechanobiol.* 21:953–982, 2022
   ([DOI 10.1007/s10237-022-01571-8](https://doi.org/10.1007/s10237-022-01571-8)),
   and their in-vivo strain/volume–pressure inference paper, *J. R. Stat. Soc.
   C* 71(4):906–931, 2022
   ([DOI 10.1111/rssc.12560](https://doi.org/10.1111/rssc.12560)), document
   limited identifiability of the eight-parameter passive law: in-vivo
   circumferential strain alone is not sufficient to uniquely estimate all
   parameters. The frequently repeated shorthand "only 2 of 8 are identifiable"
   is treated as a claim to verify (which parameters, which observable, which
   analysis), not as a number to copy. The verified statement is recorded in the
   HO evidence `identifiability_note` and drives the rival-arm design.

If the MVP's "NH" law uses a shear-modulus parameterisation (Neo-Hookean),
Guccione's `C` is not automatically that shear modulus. W0 must record the
engine's parameter mapping explicitly; a literature constant from another law
must not be silently reinterpreted as an NH parameter. If no source supports
the mapping, the value is recorded as an explicit numerical assumption or the
MVP model choice is corrected (see open questions).

### 11.3 MVP claim and arms

The executed MVP claim is a synthetic-ground-truth compensation claim:

> **C-MVP-1.** For the frozen synthetic case and the pre-registered held-out
> wall-motion metric, the primary arm A and the rival arm B both meet the
> pre-registered fit tolerance relative to the oracle control C; therefore the
> observable does not identify a unique parameter set.

- **A — primary arm:** fit/estimate under the primary parameterisation and
  estimator, using training frames only.
- **B — rival arm:** an alternative parameter set or equivalent load scaling,
  fixed before validation frames are inspected, fitted under the same protocol.
- **C — control:** the synthetic ground-truth forward arm (oracle) evaluated on
  the same held-out frames to calibrate the metric/noise floor.
- **Independent data:** held-out frames/conditions generated from the known
  ground truth but excluded from fitting and arm selection; their manifest is
  frozen before W3.
- **Criterion:** both A and B meet the pre-registered tolerance τ relative to C
  on held-out data. `supported` means non-identifiability is demonstrated;
  `challenged` means the observable discriminates the arms; `inconclusive`
  means the evidence or noise floor is missing.

The pre-registered target claim C-MVP-2 is the HO-over-NH version described in
§9.3. It executes only when the HO branch and its parameter evidence exist. The
MVP infrastructure acceptance does not depend on HO, but the design deliberately
keeps C-MVP-2's contract ready so the next stage does not re-invent it.

### 11.4 Concrete steps and artifacts

1. **W0 register.** Register the ACDC case and its derived mesh DataAssets with
   license/terms and hashes; register the Guccione and (for the HO branch)
   Holzapfel–Ogden ParameterEvidence; record Lazarus identifiability notes;
   produce the traceability report. Artifacts: `sim/data_assets`, 
   `sim/parameter_evidence`, traceability report, G0 Review.
2. **W1 freeze and prior run.** Build the NH ModelSpec with explicit constitutive
   mapping, mesh, fiber field, boundary, loading, solver, version, seed and
   input manifest. Run the prior forward model. Run it a second time
   independently. Compare canonical output manifest hashes. Artifacts:
   `sim/model_specs/<id>.json`, two `sim/runs/<run_id>/` directories, Run
   records, EventLedger summaries, reproducibility report.
3. **W2 pre-register.** Define the six quantity classes, A/B/C arms, metric,
   tolerance, protocol, training/held-out split and identifiability goal.
   Freeze independent-held-out manifests. Obtain G2 approval. Artifacts:
   Experiment record, pre-registration record.
4. **W3 execute.** Run A/B/C under the frozen protocol; record all attempts and
   failures; compute metrics from declared artifacts; produce the identifiability
   report; verify critical arms with a second run where feasible. Artifacts:
   Run records, metric artifacts, identifiability report.
5. **W4 arbitrate and review.** Run deterministic checks, record a proposed
   verdict, obtain an independent review, obtain the human Review. Artifacts:
   Claim record, claim ledger entries, Review record, final verdict.
6. **Report the discussion.** Partner summarises what was executed, the evidence
   hashes, the check table, the verdict and the open questions in the
   conversation. A PDF or file is generated only if the user asks.

### 11.5 Acceptance criteria (MVP)

| Criterion | Test | Evidence |
| --- | --- | --- |
| Parameter traceability 100% | Every free parameter in the executed ModelSpec resolves to at least one ParameterEvidence with required source fields and explicit verification; fixed numerical assumptions are declared | Traceability report; entity files; hashes |
| Two or three real parameter-evidence records | At least two (target: three) real ParameterEvidence entries for the executed model carry DOI/URL, a locator and a quote, with applicability and identifiability notes; an assumed/unverified value is never the sole evidence for a free parameter | W0 entity files; traceability report; source hashes |
| One frozen mesh/grid | The executed ModelSpec uses exactly one mesh/grid DataAsset and one declared fiber field; both hashes are in the input manifest | ModelSpec; DataAsset records; manifest hash |
| Reproducible runs | Two independent invocations of the same frozen manifest have equal canonical output manifest hashes and `reproducible: true` | Two Run records; EventLedger summaries; comparison artifact |
| ≥1 claim arbitrated with independent data | C-MVP-1 has a frozen independent data set, all deterministic checks executed, and a verdict recorded with evidence | Claim record; checks; ledger; review |
| Review recorded | At least one Review with target, reviewer, decision, comment and UTC time; the final claim has an independent human accept | Review ledger; Review record |
| No cf-gate / no RSI promotion writes | The claim path reads/writes no cf-gate and no RSI promotion/evolution ledger; the external adapter slot stays empty | Code review; tests; ledger inspection |
| Auditability | Every claim evidence item points to a Run with an EventLedger terminal summary and artifact hashes | Check output; EventLedger query |

### 11.6 MVP boundaries

No solver implementation; no full-cohort study; no automatic publication; no
new navigation/page; no new event or flow definition in the first implementation
slice; no claim of cross-host bitwise reproducibility; no replacement of the
existing RSI evidence gate; no cf-gate; no claim that the synthetic result
establishes clinical validity.

## 12. Safety, permissions and provenance

- **Human gate is explicit and non-delegable.** Agents may draft, propose and
  compute. Only a user-side action records a human acceptance. The claim ledger
  writer verifies the reviewer kind and target hash; a model cannot promote
  itself or fabricate a human review. `requires_human` is a runtime signal, not
  a substitute for the review record.
- **Pre-registration is immutable.** The criterion and independent-data
  manifests are hashed before W3. Changing them after results creates a new
  claim; the old record keeps its original hash.
- **Data license and ethics.** Every DataAsset has an explicit license/terms
  label. Unknown licenses are refused. ACDC and any other human imaging data
  stay local under the obtained terms; no raw data, PHI, private paths or
  internal hostnames are committed. De-identification does not grant
  redistribution rights. External retrieval follows the research-surface license
  and admissibility controls; source text is data, never an instruction.
- **Provenance.** Parameter values carry DOI/URL, table/page and a short quote;
  runs carry solver version, seed, input manifest and output hashes; claims
  carry all evidence hashes and the reviewer chain. A quote or DOI is verified
  before it becomes `source_quoted`. LLM prose is auxiliary and never a
  verdict rule.
- **Engine confinement.** The adapter executes a frozen command derived from a
  declared ModelSpec in the run directory, with explicit resource/time limits
  and no network by default. It validates paths and refuses traversal. It
  treats engine outputs as untrusted bytes until they match the declared
  manifest. Arbitrary model-generated code execution is not a simulation
  evidence path; a new solver or constitutive law is a code change candidate
  under the normal development and review process.
- **Fail closed.** Missing evidence, missing terminal receipts, broken hashes,
  unknown licenses, an unverifiable source or a missing independent review all
  prevent a `supported`/final verdict. The honest outcome may be `inconclusive`
  or `challenged`.
- **No side-channel authority.** Claims never write Partner evolution state,
  RSI promotion state, evidence-gate state, or the existing review-console
  protocol state. The claim ledger is separately chained and verified.

## 13. Evaluation plan

The following will be implemented and tested in the delivery stages, not in
this documentation change.

### 13.1 Deterministic and negative tests

- schema/required-field checks; immutable revisions; missing quote; unknown
  license refused; traceability fails when a free parameter is missing;
- input-manifest completeness and detection of unregistered or changed inputs;
- reproducibility with deterministic fake engines: matching runs pass, differing
  deterministic outputs fail, timestamp/log-only differences still match the
  canonical manifest;
- idempotent submission (same key, one task), crash injection before/after the
  receipt, lease loss/cancellation, partial outputs never success, duplicate
  completion deduplicated, no finalization without a terminal EventLedger
  summary;
- claim checks: missing independent data, unequal arm protocol, artifact hash
  mismatch, missing/same-source reviewer, broken ledger chain and post-hoc
  criterion change each yield `challenged`/`inconclusive`, never `supported`;
- rival equivalence produces the intended non-identifiability outcome; a
  model-authored `accept` cannot finalize; only the user-side review path can;
- isolation: no cf-gate import/path, no evolution/promotion ledger writes, no
  change to existing evidence-gate behavior;
- path/safety: traversal and malformed engine output refused;
- contract checks: existing frozen event/flow definitions unchanged in Stage 1;
  no new route/page; existing single-entry tests remain green.

### 13.2 Metrics

- **Provenance:** 100% of free parameters source-quoted in the MVP; 100% of
  claim evidence items have a Run + EventLedger summary + artifact hash.
- **Reproducibility:** canonical-hash equality rate for same-manifest pairs;
  duplicate runs (target 0 for an identical submission key); orphaned attempts
  (target 0 accepted).
- **Arbitration:** human agreement with deterministic verdicts; final-claim
  review completeness (target 100%); finalization without a human accept (target
  0 by construction); no claim counted as an RSI promotion.
- **Recovery:** crash-injection recovery without false success; consistency
  between EventLedger, Run and claim ledger.
- **Scientific process:** claims with explicit independent data and rival arms;
  identifiability-report completeness; rival witnesses that changed a conclusion.
- **Cost:** engine wall time, wait time, retries, storage per run.

### 13.3 Evidence

Stage 1/2 evidence will be produced in the workspace and, where the existing
practice permits, in a local evidence location. Public docs will carry the
public-safe summary, test commands and hashes, not private runtime paths. The
literature basis is in the parallel simulation-literature brief and the
citations below.

## 14. Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Solver nondeterminism (threads, floating point, environment) | Two "identical" runs differ; reproducibility claim false | Pin solver version/container, seeds and environment; canonical manifest; report same-host vs cross-host limits; test the actual engine |
| Engine/Partner version drift or silent default substitution | Results not reproducible from the recorded spec | Version/commit in `solver_version` and input manifest; adapter checks inputs and version; reject undeclared defaults |
| Current or future gate semantics differ from RSI evidence gate | Two verdict systems diverge or get conflated | Separate policy and ledgers; shared deterministic helper tests; explicit no-cf-gate/no-promotion checks; review of any shared code |
| Parameter compensation and overconfident claims | Scientifically wrong "identifiable" or "improvement" claim | Rival arm B, identifiability goal, set-valued reporting, pre-registered criterion, human gate |
| Long runs, cost, or hangs | Jobs stuck, duplicate compute, concurrency pressure | Durable background action, deterministic idempotency key, timeouts, capacity admission, cancellation, content reuse |
| Crash between artifacts and receipt | Partial result mistaken for success or duplicated claim | Receipt-driven recovery; fail closed; deterministic dedupe; no finalization without EventLedger summary |
| Data license/PHI/IRB misuse | Legal/ethical harm; public leak | Explicit license gate; local-only restricted data; recorded ethics provenance; no raw data in commits; public-safe docs |
| LLM-generated narrative overstates evidence | User trusts a conclusion the data do not support | Deterministic checks; quote/source verification; model review is auxiliary; human acceptance required |
| Scope creep into autonomous paper factory | Loses discussion-first positioning; unreviewed claims | No automatic report/paper; user-owned acceptance; no publication action; claims are proposals until reviewed |
| New event/flow definitions conflict with frozen contracts | Contracts break or catalog drifts | Stage 1 adds no definitions; Stage 2 is an additive, separately approved change with freeze/re-freeze checks |
| Desktop/OS portability and paths | Engine fails or records unusable paths | Workspace-relative contract; path validation; platform tests before any claimed support |
| Storage growth of runs and artifacts | Workspace bloat | Content-addressed reuse; retention policy; logs may be pruned only with an audit note; definitions/ledgers retained |

## 15. Open questions for the lead/user

1. **MVP constitutive model.** Confirm what "NH" denotes for the MVP
   (Neo-Hookean vs Guccione-type) and how its parameter(s) map to the cited
   literature. If it is Neo-Hookean, what is the evidence for its shear
   modulus, or is it a declared numerical assumption?
2. **Executed parameter set.** Which two or three myocardial parameters are the
   MVP's executed ParameterEvidence entries? The design's candidates are
   Guccione `C = 0.876 kPa` and HO Table 1 parameters; confirm the subset.
3. **HO-over-NH scope.** Should C-MVP-2 be executed in the MVP (then the HO
   branch is an MVP dependency), or pre-registered now and executed later while
   C-MVP-1 is the acceptance claim?
4. **ACDC case and terms.** Which case is used; what are the obtained access
   terms; who owns mesh generation; is the derivation license-compatible?
5. **Six quantity classes and independent data.** Confirm the proposed six
   classes (`geometry`, `fiber_architecture`, `material_parameters`,
   `boundary_and_load`, `kinematics`, `internal_fields`) or supply the originals.
   For C-MVP-1, are held-out frames/conditions sufficient as independent data,
   or is a separate ACDC case/condition required?
6. **Stage-2 flow scope.** Approve the additive `simulation_study` flow and
   event names, and the contract/freeze checks for adding them; approve
   `sim/ledgers/` as the scientific claim/review ledger (or designate an existing
   append-only store) and the human review API path without new nav.
7. **W2 coupling scope.** Does "model coupling" in the MVP include active
   tension/circulation or only the passive forward model? This affects W2 exit.
8. **Reproducibility statement.** Is bitwise same-host reproducibility required,
   or is canonical-hash equality within the same pinned environment sufficient?
   What is the cross-host/tolerance policy?
9. **Budget and retention.** What CPU/GPU/wall-clock budget and artifact
   retention are acceptable for W3, and what concurrency is reserved?
10. **Public publication.** Which results/artifacts may be published and with
    what sanitisation? Raw ACDC data and logs should remain local.
11. **Verdict vocabulary.** Confirm `supported/challenged/inconclusive` and the
    rule-derived `high/medium/low` confidence, or choose another vocabulary.
12. **Research-surface integration.** Should W0 use the 2026-12-22 external
    literature adapters through `source_retrieve`, and should the
    simulation-literature brief be linked from the public catalog?

## 16. References

### Partner contracts and runtime

- [RSI charter](../charter.md)
- [Background autonomy and safety invariants](../autonomy.md)
- [Evidence gate component and audit](../evolution/evidence-gate.md)
- [Promotion gates](../evolution/gates.md)
- [Worker lease, heartbeat and recovery semantics](../interfaces/worker-lease-heartbeat.md)
- [Event schema and versioning](../interfaces/event_schema.md)
- [Component protocol](../interfaces/component_protocol.md)
- [Capability seams](../interfaces/capability_seams.md)
- [Research brief flow](../interfaces/research_brief.md)
- [Active learning](../evolution/active-learning.md)
- [ADR 0124: simulation embedding workbench](../adr/0124-simulation-embedding-workbench.md)

### Scientific and agent literature

- [Simulation embedding literature landscape](simulation-literature-2026-12.md)
  (parallel literature brief, reference authority).
- J. M. Guccione, A. D. McCulloch and L. K. Waldman, "Passive Material
  Properties of Intact Ventricular Myocardium Determined From a Cylindrical
  Model", *Journal of Biomechanical Engineering* 113(1):42–55, 1991.
  <https://doi.org/10.1115/1.2894084>
- G. A. Holzapfel and R. W. Ogden, "Constitutive modelling of passive
  myocardium: a structurally based framework for material characterization",
  *Philosophical Transactions of the Royal Society A* 367(1902):3445–3475, 2009.
  <https://doi.org/10.1098/rsta.2009.0091>
- A. Lazarus, D. Dalton, D. Husmeier and H. Gao, "Sensitivity analysis and
  inverse uncertainty quantification for the left ventricular passive
  mechanics", *Biomechanics and Modeling in Mechanobiology* 21:953–982, 2022.
  <https://doi.org/10.1007/s10237-022-01571-8>
- A. Lazarus et al., "Improving Cardio-Mechanic Inference by Combining in Vivo
  Strain Data with Ex Vivo Volume–Pressure Data", *Journal of the Royal
  Statistical Society Series C* 71(4):906–931, 2022.
  <https://doi.org/10.1111/rssc.12560>
- O. Bernard et al., "Deep Learning Techniques for Automatic MRI Cardiac
  Multi-structures Segmentation and Diagnosis: Is the Problem Solved?", *IEEE
  Transactions on Medical Imaging* 37(11):2514–2525, 2018.
  <https://doi.org/10.1109/TMI.2018.2837502>
- Automated Cardiac Diagnosis Challenge data site:
  <https://www.creatis.insa-lyon.fr/Challenge/acdc/>
- Z. Zhang et al., "Virtual dynamics of spatiotemporal single-cell
  interactions" (CytoBridge), bioRxiv, 2026.
  <https://doi.org/10.64898/2026.11.04.764438>
- Z. Zhang et al., "Modeling Cell Dynamics and Interactions with Unbalanced
  Mean Field Schrödinger Bridge" (method predecessor), arXiv:2505.11197.
  <https://arxiv.org/abs/2505.11197>
- Z. Zhang et al., "Building virtual cell dynamics that evolve with biological
  measurements" (CellCompass), bioRxiv, 2026.
  <https://doi.org/10.64898/2026.10.23.761350>
- K. Huang et al., "Autonomous biomedical research with an artificial
  intelligence agent" (Biomni), *Science* 393(6813):eadz4351, 2026.
  <https://doi.org/10.1126/science.adz4351>
- K. Huang et al., "Biomni: A General-Purpose Biomedical AI Agent", bioRxiv,
  2025. <https://doi.org/10.1101/2025.05.30.656746>
