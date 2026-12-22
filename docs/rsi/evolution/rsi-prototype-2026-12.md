---
id: rsi_evolution_rsi_prototype_2026_12
title: RSI minimal prototype — candidate, deterministic verifier, human gate, promotion
tier: L2
authority: canonical
updated_at: 2026-12-22
owner: partner
tags: [rsi, evolution, prototype, verifier, human-gate, promotion, rollback, ledger]
schema_ref: ""
max_chars: 40000
---

# RSI minimal prototype (2026-12)

This is a small, real, deterministic implementation of the self-improvement loop
sketch in `candidate-lifecycle.md`: **candidate -> deterministic verification ->
human gate -> promotion gate**, wired to the existing evolution ledger. It is a
research/design prototype with a library API and a small human CLI; it does not
add user navigation, pages, event definitions or event/flow handlers, and it
does not wire an external causal gate.

The important property is that nothing is promoted on a narrative or a model
claim: the candidate is content-addressed, verification runs real commands in an
isolated copy and writes hash-bound evidence, a human approval must name the
same candidate and evidence hashes, and only then can files change. Promotion
writes a durable ledger event, a rollback backup and a parent/rollback pointer.

The decision record is [ADR 0126 — Minimal RSI Prototype](../adr/0126-rsi-minimal-prototype.md).

## Modules

| Module | Responsibility |
|---|---|
| `partner/evolution/rsi_candidate.py` | Immutable candidate record, input validation, immutable-core list, candidate/base hashing, replacement/diff changes, workspace persistence |
| `partner/evolution/rsi_verify.py` | Isolated deterministic verifier (baseline vs candidate temp copies), command allowlist/timeouts, before/after evidence bundle with hashes |
| `partner/evolution/rsi_gate.py` | Candidate proposal intake from a JSON spec, human approval / rejection, protected-file review, promotion gate, rollback, lookup and the CLI helper |

All three are new `rsi_*.py` files. Of the existing protected gates, only
`ledger.py` is called by this prototype; `outcome_gate.py`, `review_policy.py`,
`feature_acceptance.py`, the evidence-gate component and its experiment runner
are not called by it and were not modified.

## Lifecycle and decisions

Status values are intentionally small and explicit:

1. **candidate**: an immutable `RsiCandidate` with a `content_hash`.
2. **verification**: `verified`, `rejected` or `inconclusive`, in a saved
   evidence bundle whose `candidate_hash` must equal the candidate content hash.
3. **human approval**: `approve` or `reject`, bound to `candidate_hash` and
   `evidence_hash`.
4. **promotion decision**: `promote`, `reject` or `inconclusive`. Only `promote`
   changes files; every decision is written to the append-only decision log and
   to the evolution ledger.
5. **rollback**: a `promote` decision records backups and a rollback pointer;
   `rollback_promotion` restores them and appends a rollback record/event.

`promote` / `reject` / `inconclusive` correspond to the evidence-gate verdict
names `promoted` / `rejected` / `inconclusive`; this prototype names the
decision, not the verdict. A missing human approval is `inconclusive` (the
candidate may be approved later); a human rejection, verifier rejection,
immutable-core violation or hash mismatch is `reject`.

The gate refuses to promote when:

- the candidate hash or immutable-core flag does not verify;
- the target is in the immutable core;
- verification evidence is missing, unreadable, tampered, not bound to the
  candidate hash, `rejected`, or not `verified`;
- human approval is missing, is a rejection, is tampered, or its
  `candidate_hash` / `evidence_hash` differ from the current candidate/evidence;
- the candidate touches protected non-core paths and no bound protected-file
  review record exists;
- the live target hash changed since the candidate base revision (stale);
- the candidate cannot be applied (for example a diff does not match exactly).

## Immutable core and protected-file review

`IMMUTABLE_CORE_PATTERNS` in `rsi_candidate.py` is the explicit, human-readable
list. It mirrors the protected categories in `scripts/protected_files.json`:
gate code and schema (including `ledger.py`, `outcome_gate.py`,
`review_policy.py`, `feature_acceptance.py`, self-evolution/composer code), CI
and evaluation scripts (`scripts/**`, `benchmark/runners/**`), approval/safety/
audit code (`partner/cua/**`, approval and audit modules), secrets patterns, and
the RSI gate itself (`partner/evolution/rsi_*.py`,
`tests/test_evolution_rsi*.py`). A candidate that targets any of these is
rejected at construction (`ImmutableCoreError`); `allow_immutable=True` exists
only to record and reject a refused attempt in tests/audits, and both the
verifier and promotion gate still reject it.

The interaction-protocol category of `scripts/protected_files.json`
(`rules/**`, `partner/protocol/**`, `review_*.py`, user signals and review web
surfaces) is **not** immutable core, but a candidate touching it needs a
separate `record_protected_review` record with the same candidate and evidence
hash binding. Without it, promotion is `inconclusive`.

## Candidate API

```python
from partner.evolution import rsi_candidate as rc

candidate = rc.build_candidate(
    candidate_id="fix-add",
    kind="code_patch",                       # code_patch | config_patch | bundle
    changes=[{"path": "pkg/calc.py", "content": "def add(a, b):\n    return a + b\n"}],
    hypothesis="add() returns the sum, not the difference",
    evidence_refs=("tests/test_calc.py",),
    author="agent-b2",
    source_root="<repo>",                    # base hashes are read from here
    risk="low",                              # low | medium | high (metadata)
)
rc.save_candidate(candidate, "<workspace>")
```

Candidate requirements: valid id, kind, risk, non-empty hypothesis, author and
evidence refs, at least one change with distinct normalized relative paths, and
exactly one of `content` (replacement text, including for new files) or `diff`
(unified diff over an existing file). Paths may not be absolute or contain
`..`. `base_revision` defaults to a hash of the per-target base hashes; both the
revision and `base_hashes` are stored and re-checked before promotion. The
content hash covers every candidate field except `content_hash` itself;
`load_candidate` recomputes it and raises `CandidateIntegrityError` on mismatch.

## Deterministic verifier

```python
from partner.evolution import rsi_verify as rv

result = rv.verify_candidate(
    candidate,
    workspace="<workspace>",
    source_root="<repo>",
    checks=[{"name": "calc-tests",
             "argv": ["python", "-m", "pytest", "-q", "tests/test_calc.py"],
             "timeout": 120}],
    artifact_paths=("pkg/calc.py",),        # optional extra artifact hashes
)
# result["status"] in {"verified", "rejected", "inconclusive"}
```

Verification behavior:

- `source_root` is copied twice (baseline and candidate) into a temporary
  directory; the live tree is never modified. Common heavy directories (`.git`,
  caches, `node_modules`, venvs) are not copied.
- The candidate base hashes must match the copied baseline, otherwise the result
  is `rejected` ("stale candidate").
- Changes are applied only to the candidate copy; a diff must match exactly one
  location (no fuzz).
- Verification checks are not self-graded. The verifier derives a frozen path
  set from the check argv: explicitly named test files, test directories, the
  pytest `conftest.py` chain and pytest configuration files. A candidate that
  targets any of those paths is `rejected` before the checks run, and the
  evidence records the frozen and blocked paths. Source files and unreferenced
  test files are not frozen.
- The same command list runs against baseline and candidate. Commands are argv
  lists (never a shell), have per-command timeouts, and are limited to the
  executable allowlist `python` / `python3` / `pytest` (and `.exe` variants).
  The environment is sanitized: `PYTHONPATH` points at the temp copy,
  `PYTHONHASHSEED=0`, `PYTHONDONTWRITEBYTECODE=1`,
  `PARTNER_RSI_OFFLINE=1`, and no parent secrets/proxy variables are passed.
- Pass rule: every candidate command exits 0 without timing out **and** no
  command that passed on the baseline fails on the candidate. A command failure
  or timeout is `rejected`; supplying no commands is `inconclusive`.
- Evidence records command argv, timeout, before/after exit code and timeout
  flags, stdout/stderr SHA-256 digests and lengths, per-target before/after
  hashes, optional artifact hashes, status, reason, candidate/base hashes and a
  timestamp. `evidence_hash` covers all other evidence fields and is saved under
  `<workspace>/state/evolution/rsi/candidates/<candidate_id>/evidence-<hash-prefix>.json`.

The verifier's before/after results are evidence for this deterministic check
list; it is not a held-out benchmark, a statistical experiment or an LLM
judgment.

## Human gate

```python
from partner.evolution import rsi_gate as rg

rg.record_approval("<workspace>", candidate, result["evidence_hash"],
                   reviewer="human-reviewer", decision="approve",
                   reason="verified and scoped")
# decision="reject" records a human rejection instead.
```

`record_approval` requires an existing evidence bundle whose hash equals the
supplied `evidence_hash`, then appends a hash-sealed record containing
`reviewer`, `decision`, `reason`, `decided_at`, `candidate_hash` and
`evidence_hash` to `approvals.jsonl`. The latest record is authoritative; all
lines are hash-checked on read, so tampering a record blocks promotion. The
store is append-only, so an earlier approval cannot be silently rewritten; a
new approval must name the new evidence hash. `record_protected_review` uses the
same mechanism for protected non-core candidates.

The small CLI exposes the same operations for a human:

```bash
python -m partner.evolution.rsi_gate propose --workspace <ws> --repo <repo> \
  --spec <spec.json> [--base-revision <rev>]
python -m partner.evolution.rsi_gate approve --workspace <ws> --candidate <id> \
  --evidence-hash <hash> --reviewer <name> --reason <text> [--decision approve|reject]
python -m partner.evolution.rsi_gate protected-review --workspace <ws> \
  --candidate <id> --evidence-hash <hash> --reviewer <name> --reason <text>
python -m partner.evolution.rsi_gate verify --workspace <ws> --candidate <id> \
  --source <repo> --checks <checks.json> [--timeout 60]
python -m partner.evolution.rsi_gate promote --workspace <ws> --candidate <id> --repo <repo>
python -m partner.evolution.rsi_gate rollback --workspace <ws> --candidate <id> --repo <repo>
python -m partner.evolution.rsi_gate status --workspace <ws> --candidate <id>
```

`checks.json` is a JSON list of `{"name", "argv", "timeout"}` objects.
`spec.json` is a JSON object with the candidate fields (`candidate_id`, `kind`,
`changes`, `hypothesis`, `evidence_refs`, `author`, and optional `risk`,
`base_revision`, `created_at`). `propose` validates the spec, reads base hashes
from `--repo` and saves a content-hashed candidate; it runs no shell, network
or git command and rejects unknown spec fields. The candidate or verifier
cannot call the approval API or bypass it; the promotion gate always reads the
durable approval record and checks the hash binding.

## Promotion gate, lineage and rollback

```python
decision = rg.promote_candidate("<workspace>", candidate.candidate_id, repo_root="<repo>")
# decision["decision"] == "promote" -> files were replaced; otherwise unchanged.
```

A `promote` record contains `candidate_id`, `candidate_hash`, `evidence_hash`,
`approval_hash` (and `protected_review_hash` when applicable), `promotion_id`,
`applied` paths, `parent_promotion_id` (the latest active overlapping promotion),
a `rollback` object (backup directory, per-target pre-hash/created flag, restore
command) and a `lineage` object. All decision fields are covered by
`decision_hash`. The record is appended to
`<workspace>/state/evolution/rsi/decisions.jsonl`, written as the candidate's
`decision.json`, and appended to the existing evolution ledger as an
`evolution.rsi_promotion` event with the candidate's ledger subject
`rsi:<candidate_id>`. The ledger's hash chain and external anchor therefore
cover promotion history.

Before writing, promotion backs up existing target files under
`<workspace>/state/evolution/rsi/candidates/<candidate_id>/promotions/<promotion_id>/backup`.
If the apply or the ledger append fails, written files are restored from the
in-memory originals. `reject` and `inconclusive` decisions never touch the live
tree; they are still recorded in `decisions.jsonl`, `decision.json` and the
ledger. Promotion is idempotent for an already-active candidate hash.

```python
rg.rollback_lookup("<workspace>", candidate_id="<id>")      # or target="pkg/calc.py"
rg.rollback_promotion("<workspace>", "<id-or-promotion-id>", repo_root="<repo>")
```

`rollback_lookup` returns the latest matching promotion, its rollback record and
`status` (`promoted` or `rolled_back`), plus the parent pointer.
`rollback_promotion` checks backup hashes, restores modified files, removes
files created by the promotion, appends a rollback record (`rollbacks.jsonl`,
`rollback.json`) and an `evolution.rsi_rollback` ledger event.

## Integration with existing evidence/ledger

- **Ledger**: `rsi_gate` appends through
  `partner.evolution.ledger.append_event`; the tests use `read_events` and
  `verify_chain` to check the chain and external anchor. Event types added as
  payloads are `evolution.rsi_approval`, `evolution.rsi_protected_review`,
  `evolution.rsi_promotion` and `evolution.rsi_rollback`. They are ledger
  events, not new event-flow definitions, and do not change handler signatures.
  Before applying a promotion, the gate calls `ledger.verify_chain` read-only
  with its default external-anchor requirement. A broken chain or a
  missing/unmatched anchor fails closed: the gate records a `reject` decision
  in its local decision log without appending an event to the compromised
  ledger, and the live tree is unchanged. Tests direct the existing external
  anchor (`PARTNER_EVOLUTION_ANCHOR_DIR`) to a temporary directory.
- **Evidence gate**: the external evidence-gate adapter slot is empty in this
  version (`partner/evolution/evidence_gate_adapter.py` returns `inconclusive`),
  so the prototype does not fabricate a verdict from it. The evidence bundle is self-contained and can later be adapted into
  the evidence-gate contract; that adaptation is not claimed here.
- **Human-approval reuse**: `protocol_approval.py` and `protocol_patch.py`
  approve rules/rubrics/rule-patches specifically, and `apply_pipeline.py`
  consumes candidates without a hash-bound human approval record. The prototype
  therefore implements its own durable approval record and reuses the ledger
  rather than modifying those protected modules.
- **Outcome/benchmark gates**: `outcome_gate.py`, `paired_metrics_gate`,
  `benchmark_gate.py`, `feature_acceptance.py` and the evidence-gate component
  remain authoritative for their existing flows and were not changed. The RSI
  prototype is a separate candidate path with its own deterministic checks; it
  does not call those gates and is not wired into `lab.py`, `daemon.py`,
  `apply_pipeline.py` or `production_apply.py`.

## Tests

`tests/test_evolution_rsi.py` uses temporary mini repos and workspaces. The
verifier actually runs commands (a tiny pytest file and `python -c`) and compares
hashes. Cases include: happy path promote with evidence/ledger lineage; verifier
failure -> reject; human rejection; missing human approval; tampered candidate
and tampered evidence hashes; approval bound to old evidence; immutable-core
candidate; protected-file review requirement; inconclusive without evidence or
with no checks; two-step parent lineage and rollback restore; CLI approval;
unified-diff candidate; executable allowlist; stale base; input/path validation;
self-graded check rejection for both pytest-module and direct-file check argv;
unreferenced test-file edit allowed; broken ledger chain and missing external
anchor rejected; CLI `propose -> verify -> approve -> promote -> rollback`
end-to-end; and unknown spec field rejection. 23 tests pass on 2026-12-22.

```bash
PYTHONPATH=. python -m pytest tests/test_evolution_rsi.py -q
```

## Coverage of the 2026-12 brief

| Brief item | Status | Where / reason |
|---|---|---|
| OpenAI, Anthropic and Google DeepMind RSI landscape with sources | Done | [RSI landscape](rsi-landscape-2026-12.md) |
| Borrowable protocols (evidence, control arm, immutable core, human gate, lineage audit) | Done | [RSI landscape](rsi-landscape-2026-12.md) "Protocols worth borrowing" |
| Gap analysis against current `partner/evolution/**` and `docs/rsi/**` | Done, with open gaps | [RSI landscape](rsi-landscape-2026-12.md) "Gap analysis"; prototype gaps below |
| No cf-gate | Done | No cf-gate import, path or verdict; the external evidence-gate adapter remains the empty slot |
| Candidate generation | Partial | `build_candidate` and the `propose` CLI accept a hand-authored hypothesis, change and evidence refs; there is no generator from failures or feedback |
| Deterministic verifier | Done | `rsi_verify.py` runs real commands on isolated baseline/candidate copies |
| Existing evidence gate / benchmark / outcome gates | Not wired | Only `ledger.py` is called; the evidence-gate component and its A/B/C runner are not |
| Evolution ledger | Wired | `rsi_gate.py` appends `evolution.rsi_*` events through `ledger.append_event` |
| Human gate | Done | Hash-bound approval record; local and unsigned (see limitations) |
| Promotion gate | Done | `promote_candidate` requires verified evidence plus bound approval and writes a rollback pointer |
| Tests | Done | 23 tests pass on 2026-12-22 |
| Frozen event/flow contracts | Unchanged | No event or flow definitions were added or modified |
| Dedicated ADR | Done | [ADR 0126 — Minimal RSI Prototype](../adr/0126-rsi-minimal-prototype.md); ADR 0124 covers the separate simulation workbench and ADR 0117 is the earlier RSI goals/roadmap |

## Limitations and what remains

- **Trust boundary**: approval and evidence files are local and hash-bound but
  unsigned. A process with write access to the workspace can forge an approval
  or replace candidate + evidence + approval together. The evolution ledger's
  external anchor detects history edits, not human identity. Production needs an
  authenticated human approval route/token (for example the existing review API)
  and/or a signed approval record.
- **No network sandbox**: the verifier itself makes no network calls and runs
  allowlisted commands with a sanitized environment, but a Python command could
  still open a socket. Production should run verification in an OS/container
  network-isolated sandbox.
- **Test integrity is argv-derived**: the verifier freezes only test
  files/directories, the pytest `conftest.py` chain and pytest configuration
  that the supplied check argv references. It does not freeze all of
  `tests/` or arbitrary helper modules imported by a test. A held-out
  evaluation needs an isolated evaluation checkout or a stronger freeze
  policy.
- **Ledger chain check requires the external anchor**: promotion calls
  `ledger.verify_chain` with its default anchor requirement, so the workspace
  ledger must have a matching anchor under `PARTNER_EVOLUTION_ANCHOR_DIR`.
  Tests direct the anchor to a temporary directory. A broken chain or a
  missing/unmatched anchor fails closed; it is not silently treated as a
  local-only check.
- **No pipeline wiring**: the prototype is not called by `lab.py`, `daemon.py`,
  `apply_pipeline.py` or `production_apply.py`, and it does not call the
  evidence-gate component, `benchmark_gate.py`, `outcome_gate.py` or
  `feature_acceptance.py`. It is a standalone minimal path, not the production
  evolution loop.
- **Cost**: verification copies the workspace twice per run. Targeting the
  copied subtree instead of the whole repo is future work for large trees.
- **LLM candidate generation** (turning failures/feedback into hypotheses,
  patches and evidence refs) and a full autonomous loop are intentionally out
  of scope. There is no daemon, automatic trigger, new event/flow or UI. A human
  or caller must create candidates, run the verifier, approve and promote.
- **Risk levels** are recorded metadata only; a future policy may require extra
  review for `high` risk.
- **Diff scope**: unified diffs support modifications with exactly one matching
  context block; new files should use replacement `content`. Rename/mode
  changes are not supported.
- **Durability scope**: the local approval/decision JSONL copies are not
  independently anchored or backed up the way target-file rollbacks are; their
  ledger events are covered by the ledger chain and external anchor. A local
  record and its ledger event are written separately, so an interrupted write
  can leave one without the other; promotion checks the local records.
- **No external causal-gate integration**, by design for this version.
