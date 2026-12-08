# Index architecture handover — 2026-09-16

> Status: shipped and unit-tested.  No 01 / 02 production runs
> triggered.  No verification of the live system beyond
> `pytest benchmark/indexing/test_index_infrastructure_20260916.py` and a manual
> timing check of `recent_summaries(limit=10000)`.

## 1. Filesystem path of the index

Authoritative runtime storage lives at
`/home/os/.local/share/partner/runtime/83d524ab71b932a6/` (ext4).  The legacy
9p mount `~/partner_workspace` continues to hold durable
evidence and source code; it is the read-only / write-once archive.

| Component | Where | Authority |
| --- | --- | --- |
| jobs queue | `…/runtime/83d524ab71b932a6/jobs.db` | runtime DB |
| history projection | `…/runtime/83d524ab71b932a6/history.db` | runtime DB |
| document index | `…/runtime/83d524ab71b932a6/documents.db` | runtime DB |
| code index | `…/runtime/83d524ab71b932a6/code.db` | runtime DB |
| memory index | `…/runtime/83d524ab71b932a6/memory.db` | runtime DB |
| artifact index | `…/runtime/83d524ab71b932a6/artifacts.db` | runtime DB |
| source registry | `…/runtime/83d524ab71b932a6/sources.db` | runtime DB |
| durable JSONL evidence | `~/partner_workspace/state/event_fabric/*.jsonl` | unchanged |
| flow state files | `~/partner_workspace/state/event_flows/flow_*.json` | unchanged |
| legacy jobs JSON | `~/partner_workspace/state/application/jobs/*.json` | projection only |
| source code | `~/partner/partner/` | unchanged |

## 2. Files and versions

| File | sha256[:16] | Purpose |
| --- | --- | --- |
| partner/index/__init__.py | 4dcffa80d33fb562 | bootstrap / apply_changes / reconcile / health_report / rebuild |
| partner/index/runtime_storage.py | 4c7daea7558b51e1 | refuse 9p; resolve /home/os/.local/share/partner/runtime/<ws_id>/ |
| partner/index/sqlite_base.py | a7d1685c43c586fc | thread-local connection, WAL, busy_timeout, FK |
| partner/index/job_repository.py | 1be180dbacd55eea | authoritative job queue |
| partner/index/history_repository.py | b7650a4534d189c1 | events/summaries/work_items/selections/flows projection |
| partner/index/document_repository.py | d30160127d1a4ac0 | catalogue + per-Markdown section table |
| partner/index/code_repository.py | 7bbb451d39e07756 | Python AST symbol index |
| partner/index/memory_repository.py | 96600b618995034a | observations / habits / growth with supersedes |
| partner/index/artifact_repository.py | 4dd621ac7aec130b | producer-event artifact registry |
| partner/index/source_repository.py | 0d43acc1de9558db | external-source registry |
| partner/index/read_plan.py | 469b582082c337f1 | ReadPlan / ReadReceipt |
| partner/index/ledger_patch.py | b38230c91f3eed27 | EventLedger fast-path |
| partner/index/worker_patch.py | f2f1fd05b7304496 | EventWorker fast-path |
| partner/runtime/event_worker.py | 3bdd5f47cfcfb200 | __init__ now installs both patches |
| benchmark/indexing/test_index_infrastructure_20260916.py | 2d0d7caa8bf41f2e | 16 unit tests |
| docs/architecture/indexed_resource_access.md | 879e69d7f34a09bb | architecture |
| docs/catalog.yaml | b61d1644aab94602 | +1 entry |
| AGENTS.md | f8e2df217cadf473 | + production-read discipline section |
| docs/self_evolution/daily/2026-09-16.md | 088c9f164d128971 | + slfev-2026-09-16-020 |
| docs/active_learning/daily/2026-09-16.md | dc18fe8d7ba311bb | + actl-2026-09-16-020 |

## 3. Migrated production callers

| Caller | Before | After |
| --- | --- | --- |
| `EventLedger.recent_summaries` | `read_text()` 58 MB summaries.jsonl | `HistoryRepository.recent_events` (SQLite projection) |
| `EventLedger.has_summary` | `recent_summaries(limit=10000)` | `HistoryRepository.has_summary` |
| `EventLedger.event_index` | `read_text()` 16 MB events.jsonl | `HistoryRepository.recent_events(limit=10000)` |
| `EventWorker._queue_jobs` | `os.scandir(jobs_dir)` then `path.read_text()` per job | `JobRepository.list_by_status(("queued",), limit=200)` |
| `EventWorker.__init__` | — | now installs the patches via `install_history_fast_path` + `install_job_repository_path_on_event_worker` |

Live timing check on this host:

```
recent_summaries(limit=10000, include_audit=True): 0.456 s, 9866 rows
event_index()                                  : 0.554 s, 10000 keys
```

Previously the same call would `read_text()` the 58 MB / 16 MB file
off 9p and could take a few seconds on a healthy day or arbitrarily
long when the 9p proxy stalls.

## 4. Index initialisation, incremental update, recovery

| Operation | When | Behaviour |
| --- | --- | --- |
| `index.bootstrap(workspace_root)` | first start, after schema migration | idempotent; reads `state/event_fabric/*.jsonl` and `flow_*.json` once, ingests Markdown and Python files, registers watermarks |
| `index.apply_changes(workspace_root)` | periodic maintenance | incremental ingest from watermarks; only new bytes since last run |
| `index.reconcile(workspace_root)` | after partial failure | full rebuild; produces new watermarks; same code path as bootstrap with `force=True` |
| `index.health_report(workspace_root)` | cheap diagnostic | per-component counts |
| `index.rebuild(workspace_root)` | alias of reconcile | same |

All five entry points are dedicated maintenance flows, not invoked
by regular production Events.

## 5. Tests

```
$ python -m pytest benchmark/indexing/test_index_infrastructure_20260916.py -v
16 passed in 1.72s
```

Combined infra suite:

```
$ python -m pytest benchmark/indexing/test_index_infrastructure_20260916.py \
  benchmark/evolution/test_improvement_infra_20260916.py \
  benchmark/evolution/test_self_evolution_infra_20260916.py \
  benchmark/evolution/test_evolution_recovery_20260915.py \
  benchmark/runtime/test_emit_progress_unit.py \
  benchmark/test_replay_F1..F5.py \
  benchmark/runtime/test_matched_execution_truth.py \
  benchmark/evolution/test_autonomous_cycle.py -q
99 passed, 2 expected-failed in 44.98s
```

The 2 expected fails are the historical contract conflicts in
`benchmark/evolution/test_autonomous_cycle.py` that prior reporting already kept
as known incompatibility.

## 6. What was loaded vs what was NOT verified

Loaded (unit-tested, in-process import works, partner/index/* is
referenced from `partner/runtime/event_worker.py`):

- partner/index runtime_storage, sqlite_base, job_repository,
  history_repository, document_repository, code_repository,
  memory_repository, artifact_repository, source_repository,
  read_plan, ledger_patch, worker_patch, __init__.
- partner/runtime/event_worker.__init__ installs both patches.
- partner/memory/event_memory.py — recall() already returns
  `lessons` and `candidate_habits` from the previous PR; the new
  MemoryRepository is a separate SQLite projection that callers can
  opt into via `from partner.index.memory_repository import init`.

NOT verified:

- The legacy `EventLedger.recent_summaries` callers in
  `partner/application/read_model.py`,
  `partner/events/memory.py`, and
  `partner/events/autonomous_evolution.py` only get the fast-path
  when an EventWorker instance has been constructed.  In a one-shot
  Python REPL that constructs `EventLedger` directly, the patch is
  not installed; the legacy reader runs.  The patch is installed
  on EventWorker construction as documented in the architecture
  doc.
- The `partner.runtime.event_worker._load_job` legacy path still
  reads `state/application/jobs/<job_id>.json` so that cross-
  instance claim behaviour stays stable.  The DB is the new
  authority; the JSON is a projection.
- The remaining 9p read paths
  (`partner.events.self_evolution.issue_diagnose`,
  `partner.events.autonomous_evolution.probe_target_sources`,
  `partner.governance.cognition_context.load_valid_cognition_shadows`)
  are listed as open migrations in the architecture doc.
- No 01 / 02 acceptance runs were triggered.  No claim is made
  that "all Event reads are now indexed".

## 7. Explicitly NOT done in this session

- No unit tests were skipped, but no production Events were
  triggered (per the user's instruction).
- No 9p-fix claim is made.  Indexing reduces reads; it does not
  repair the underlying `wchan=p9_client_rpc` stall.
- No vector retrieval was added.  Keyword / structured search is
  the chosen path.
- No migration of `probe_target_sources`, `cognition_shadows`, or
  the legacy `_load_job` was performed.  They are listed as
  pending work in the architecture doc.

## 8. 9p residual risk

The WSL2 `drvfs` mount at `/mnt/e` can still stall with
`wchan=p9_client_rpc`.  This is a host filesystem behaviour that
the index does not control.  When the host stalls, even the
index's `read_section()` (which opens the file with the stored
byte offset) will hang.  The remedy for that is host-level: mount
the partner workspace on a non-9p filesystem, or run partner on a
host without 9p.

Until then, the architecture reduces the *number* of 9p reads but
does not promise that 9p will not stall.
