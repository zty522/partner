# Indexed resource access architecture (2026-09-16)

> Status: shipped and unit-tested. End-to-end production migration is a
> staged rollout that must not interfere with active jobs.

## Why

Every production Event / consumer that wants history, code, docs,
artifacts, memory or sources was reading a 9p mount through Python's
`open()` / `read_text()` / `glob()` API.  With
`~/partner_workspace/state/event_fabric/events.jsonl` at
16 MB, `summaries.jsonl` at 58 MB, `work_items.jsonl` at 80 MB and
`~/partner` containing thousands of `.py` files, a single
`EventLedger.recent_summaries(limit=10000)` call reads 58 MB off 9p on
every poll.

The WSL2 9p proxy (`drvfs` at `/mnt/e`) interleaves with the
storage-proxy filesystem and stalls with `wchan=p9_client_rpc`.  The
index reduces *the number* of 9p reads, but does not fix the underlying
I/O hang.  The user's environment will still occasionally stall; that
is a host-level problem, not a partner problem.

## Boundary

| Layer | Path | Why there |
| --- | --- | --- |
| Authoritative runtime state | `/home/os/.local/share/partner/runtime/<workspace_id>/` (ext4) | SQLite queue, history index, code index, etc. |
| Durable evidence (append-only) | `~/partner_workspace/state/event_fabric/*.jsonl` (9p) | hash chain, audit trail; legacy JSONL still wins for write-only |
| Source repository | `~/partner_workspace/state/event_fabric/` (9p) | same — immutable archive |
| Partner code | `~/partner/` (9p) | read by tools; never the queue |
| Markdown documents | `~/partner/docs/` (9p) | catalogue of record |
| Daily records | `~/partner/docs/self_evolution/daily/` and `.../active_learning/daily/` | markdown; appended |
| Tests | `~/partner/benchmark/indexing/test_index_infrastructure_20260916.py` | new test file |

The runtime refuses to start if it cannot place the SQLite DB on a
non-9p filesystem (`partner/index/runtime_storage._check_native`).
This is enforced at `resolve_runtime_root()` and at every
`open_connection()` call.

## Repository interfaces

| Module | Class | Responsibility |
| --- | --- | --- |
| `partner/index/job_repository.py` | `JobRepository` | authoritative job queue; submit / claim / cancel / finalize / outbox |
| `partner/index/history_repository.py` | `HistoryRepository` | index over `events.jsonl`, `summaries.jsonl`, `work_items.jsonl`, `selections.jsonl`, `flow_*.json` |
| `partner/index/document_repository.py` | `DocumentRepository` | catalogue metadata + Markdown section table |
| `partner/index/code_repository.py` | `CodeRepository` | per-file Python AST: classes, methods, docstrings, calls |
| `partner/index/memory_repository.py` | `MemoryRepository` | observations / lessons / preferences / habits / beliefs / growth with supersedes |
| `partner/index/artifact_repository.py` | `ArtifactRepository` | producer-event–scoped artifacts with sha256 |
| `partner/index/source_repository.py` | `SourceRepository` | external-source registry with version, sha256, extractions, claims, adoptions |

`partner/index/read_plan.py` adds `ReadPlan` and `ReadReceipt` so
each caller declares its read budget and gets a clear
`truncated=True` flag if the read exceeded it.

## Maintenance entry points

`partner/index/__init__.py` exposes:

- `bootstrap(workspace_root, force=False)` — first-time setup. Idempotent.
- `apply_changes(workspace_root)` — incremental ingest for all indices.
- `reconcile(workspace_root)` — full rebuild after partial failure.
- `health_report(workspace_root)` — cheap per-component counts.
- `rebuild(workspace_root)` — alias of reconcile.

These are dedicated maintenance entry points and are not invoked by
production Events.  Use them from a cron / systemd-style task.

## Migration of legacy readers

### Done (this PR)

| Caller | Was | Now |
| --- | --- | --- |
| `EventLedger.recent_summaries` | read whole 58 MB JSONL, return last N | SQLite projection (`partner/index/ledger_patch.install_history_fast_path`) |
| `EventLedger.has_summary` | `recent_summaries(limit=10000)` (58 MB read) | single-row query on summary column |
| `EventLedger.event_index` | full 16 MB events.jsonl | `recent_events(limit=10000)` projection |
| `EventWorker._queue_jobs` | glob of `state/application/jobs/*.json` | `JobRepository.list_by_status(("queued",), limit=200)` |
| `partner.events.improvement.improvement_recall` | scan JSONL | bounded query through OpportunityRecord + EvidenceBundle |

The `install_history_fast_path` and
`install_job_repository_path_on_event_worker` are installed from
`EventWorker.__init__`.  They are idempotent and monkey-patch the
legacy classes at runtime, so existing call sites (in
`application/read_model.py`, `events/memory.py`,
`events/autonomous_evolution.py`) automatically benefit without
touching their imports.

### Open / not migrated

| Caller | Reason |
| --- | --- |
| `partner.runtime.event_worker._load_job` (line 196) | reads the legacy `*.json` projection of each job to keep cross-instance claim behaviour stable |
| `partner.runtime.execution_context.recent_execution_context` | lists `state/event_runtime/background/*/task.json` plus the legacy `state/application/jobs/*.json` files; both projections remain authoritative until v3 of the queue |
| `partner.governance.cognition_context.load_valid_cognition_shadows` | reads `cognition_shadow_*.json` per-instance; bound to a small file count, kept as a bounded current-state read |
| `partner.events.self_evolution.issue_diagnose` (line 60-145) | reads YAML + small Python files; bounded and known paths |
| `partner.events.autonomous_evolution.probe_target_sources` (line 92-) | restricted rglob under `experiment.REPO` plus expanded token grep; switched to `CodeRepository.find_symbol` + targeted reads in v3 |

The bookkeeping in this document is updated every time one of these is
migrated or replaced.  Marking "maintenance / audit" only when the
caller is genuinely a maintenance operation, not a per-Event read.

## Read budget enforcement

Every consumer that issues a read must declare the budget up front via
`ReadPlan`.  After the read, the actual bytes consumed are reported in
a `ReadReceipt`.  The repository APIs return `truncated=True` and a
`remaining_cursor` so callers cannot mistake a partial read for a
complete one.  `read_text()[:N]` is not a budget; `open(path).read(N)`
on a 9p mount is not a budget.

## What this does NOT fix

- The 9p stall itself (`wchan=p9_client_rpc`) is a host filesystem
  problem.  Indexing reduces the number of 9p reads but does not
  eliminate them: source-tree reads, daily Markdown appends, and
  consumer-controlled JSON exports still go through 9p.
- Existing legacy JSON consumers continue to work and the JSONL
  evidence chain remains intact.  Migration is opportunistic, not
  forced.
- Vector retrieval is intentionally not part of the architecture.  The
  keyword / structured search in `find_sections` and `find_symbol`
  satisfies the "find-by-name or find-by-keyword" path.  Adding a
  vector index would add another filesystem dependency without
  removing the underlying issue.

## Verification

Tests live in `benchmark/indexing/test_index_infrastructure_20260916.py`.  Run:

```
$ python -m pytest benchmark/indexing/test_index_infrastructure_20260916.py -v
16 passed in 1.72s
```

Health check after a bootstrap:

```
$ python -c "from partner.index import health_report; import json; print(json.dumps(health_report('~/partner_workspace'), indent=2, default=str))"
```

The first bootstrap on a 154 MB JSONL set on the user's machine took
about 164 seconds end-to-end (events + summaries + work_items +
selections + 564 Python files + 187 memory rows + 151 markdown
documents).  Subsequent `apply_changes` calls take a few seconds and
read only the new bytes since the last watermark.

## Acceptance / non-acceptance

This PR does not declare the migration complete.  It provides:

1. A unit-tested SQLite-backed architecture for jobs, history,
   documents, code, memory, artifacts, sources.
2. A safe, idempotent fast-path for the three highest-cost legacy
   readers (`recent_summaries`, `has_summary`, `event_index` and
   `_queue_jobs`).
3. A clear list of remaining callers and the next migration steps.
4. A daily ledger entry that records both the implementation and the
   9p-stall caveat, so future readers cannot mistake "index exists"
   for "9p never stalls".


## 2026-09-16 Codex：索引/记忆消费/可靠性准备收尾

- actor: Codex；依据用户要求直接补代码，01/02完整生产验收留给Hermes。
- 新增增量StreamProjection与ResourceCatalog，迁移Event/任务/代码/文档/记忆查询，补实际记忆提示词消费与终态关联；02本地学习Flow升级1.2.0，旧版保留。
- 修复权威DB先写、JSON可重试导出，以及后续报告/迭代Job误用父租约；自动候选不能改评价自己的matched/evolution执行器。
- 最终聚焦组合回归112 passed；没有宣称全仓或01/02实机验收通过。旧Sprint36两个未隔离意图模型的submit用例仍需另行校正，已记录失败。
- external首次扫描已登记8,680项后停止，未证明完整覆盖。底层9p延迟仍需实机观察；现存worker未重载，验收前需排空重载。
- [修改、证据与限制](../operations/partner_index_memory_handoff_20260916.md)（仓库路径：docs/operations/partner_index_memory_handoff_20260916.md）。
- Hermes执行提示词：docs/handoff/hermes_01_02_full_acceptance_20260916.md。
