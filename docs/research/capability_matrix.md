# Partner Capability Matrix (M0)

**Status:** `implemented_unverified`
**Generated:** 2026-09-17 19:30 Asia/Shanghai
**Audience:** Nature study planning, internal review, future benchmark authors

This matrix separates four honesty categories that must never be conflated:

| Category | Meaning |
|---|---|
| `production_present` | Real runtime code path exists; static imports work; not yet end-to-end verified. |
| `supervised_pilot_evidence` | Hermes / Codex / operators ran a manual pilot; the evidence is logged in a dated ledger, but the code path is not fully under test. |
| `static_implemented` | Implemented in this M0-M3 pass but never executed in this session. |
| `pending_external_dependency` | Requires third-party artefact (clone, download, license, expert annotation) that is not present. |

Static tools that were **not run tonight** by policy (per the Hermes prompt's hard
boundary) are still listed — they must be executed in a separate verification pass
before any "production ready" claim can be made.

---

## 1. Production runtime (existing, with dirty worktree)

| Capability | Location | State |
|---|---|---|
| Application Service / Job intake | `partner/application/service.py` | production_present (78 files modified in working tree) |
| Event Fabric (Event / Flow / Runner) | `partner/event_fabric/{models,flows,runner,ledger}.py` | production_present |
| Event Registry | `partner/event_flows/{registry,builtins}.py` | production_present |
| Indexed Resource Access | `partner/index/{job,history,document,code,memory,artifact,source}_repository.py` | production_present |
| Shared Worker / Lease / Fencing | `partner/runtime/{event_worker.py,index/worker_patch.py}` | production_present |
| JobRepository (SQLite authoritative queue) | `partner/index/job_repository.py` | production_present |
| Memory Event Memory (append-only) | `partner/memory/event_memory.py` | production_present |
| Project Protocol loader | `partner/governance/protocols.py` | production_present |
| Project Cycle, Self-Improvement Cycle, Learning-Improvement Cycle | `partner/event_flows/{cycle.py,builtins.py}` | production_present (cycle registry v1.x) |
| Autonomous Evolution v2 (40-node flow) | `partner/events/autonomous_evolution.py` | production_present, supervised_pilot_evidence (job_6753bf1c695c4898) |
| QQ bot transport | `partner/adapters/`, instance 02 `instance.log` | production_present, supervised_pilot_evidence (Bot ready at 23:18:03) |

## 2. Static implemented this M0-M3 pass (2026-09-17)

| Capability | File | State |
|---|---|---|
| Research protocol schema (H1-H4) | `partner/research/protocol_schema.py` | static_implemented |
| Protocol validator with fingerprint | `partner/research/protocol_schema.py` | static_implemented |
| Single-instance CLI send script | `scripts/messaging/partner_submit.py` | static_implemented |
| Web/QQ HTTP API scaffold | `partner/web/{app,api,job_views,sse}.py` | static_implemented (skeleton only) |
| Benchmark Suite / ProjectEpisode / RunManifest schemas | `partner/benchmark/{schemas,runs}.py` | static_implemented |
| Benchmark task family fixtures | `partner/benchmark/fixtures/` | static_implemented (3 domains x 1 fixture each) |
| ACE / GEPA / DGM adapters | `partner/research/adapters/{ace,gepa,dgm}.py` | static_implemented (self-implemented small adapters) |
| External reference manifest | `docs/dependencies/external_sources.yaml` | static_implemented |

## 3. External dependency missing / pending

| Item | Status |
|---|---|
| React/TypeScript Web frontend | pending_external_dependency (skeleton HTML only this pass) |
| assistant-ui integration | pending_external_dependency (no Node toolchain in env) |
| ACE official clone | pending_external_dependency (HTTP fetch not run tonight) |
| GEPA official clone | pending_external_dependency |
| DGM official clone | pending_external_dependency |
| EvoAgentBench tasks / scoring harness | pending_external_dependency (reference docs only) |
| Expert annotation labels for benchmark tasks | annotation_pending |
| Real科研 dataset version for Figure 5 | pending_external_dependency |
| QQ live bot account for end-to-end delivery test | pending_external_dependency (channel available but no live task submitted tonight) |

## 4. Honest gaps that require a real run

These cannot be closed by static implementation alone and must be re-checked by
the next verification pass (which the M0-M3 prompt explicitly forbids tonight):

* `production_effective` claims (autonomous_evolution must complete a promote cycle on a real workspace).
* Real channel ACK for QQ attachment delivery.
* Independent baseline / candidate diff at junitxml granularity with both arms on the same code baseline.
* Real benchmark run on the freshly added task fixtures.
* Memory consumption proof: a recall must inject a real lesson_id, the LLM
  must reference it, and `usage_outcomes.jsonl` must record `causal_improvement_verified=true`
  on a downstream task.

---

## 5. How to use this matrix

* Future verification passes must produce a **delta table** from this matrix,
  changing entries only when accompanied by dated evidence.
* Nothing in the `pending_external_dependency` row is allowed to be silently
  treated as `production_present` — operators and reviewers must inspect the
  row before approving any claim.
* The "Honest gaps" section is a deliberate liability: it makes any premature
  "production ready" claim unsignable without amending this document first.

---

## 6. Generation metadata

* Branch: `main`
* HEAD: `4426e1a29c173bf750e2b400a297435a690a3745` (uncommitted; 78 dirty files)
* Working tree SHA-256 of `partner/research/protocol_schema.py`:
  `b11021ec13375dee` (12,963 bytes)
* Schema version: `research.protocol/v1`
