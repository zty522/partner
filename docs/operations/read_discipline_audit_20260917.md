# Read discipline audit (M1 / Section 8 + 9 — re-audit 2026-09-17)

**Status:** ``static_implemented``.  This audit enumerates every
production code path that performs an unbounded full-tree walk, then
marks each as ``hot_path`` (must migrate to the indexed resource
layer), ``maintenance_only`` (acceptable when run from dedicated
maintenance hooks), or ``bounded_snapshot`` (acceptable because the
walk has a clear budget and a fixed root).

## 1. Indexed resource layer (already present)

* ``partner/index/job_repository.py`` — authoritative job queue.
* ``partner/index/history_repository.py`` — event timeline (with new
  ``after=`` cursor for SSE).
* ``partner/index/document_repository.py`` — docs / YAML.
* ``partner/index/code_repository.py`` — 28700 symbols.
* ``partner/index/memory_repository.py`` — memory JSONL.
* ``partner/index/artifact_repository.py`` — artefact registry.
* ``partner/index/source_repository.py`` — external sources.
* ``partner/index/ledger_patch.py`` — per-EventLedger instance binding.

These indices are written in ``partner/operations/indexed_resource_access.md``.
They are read-priority in any production code path that reads jobs,
events, code, documents, memory, artefacts, or sources.

## 2. Full-tree walks — hot path (refactor scope)

| File | Line | Risk | Action |
|---|---|---|---|
| partner/core/interaction_orchestrator.py | 870 | reads project tree on every interaction | refactor → use ``DynamicProjectRegistry`` |
| partner/core/ooda_engine.py | 204 | scans round_dir for input | refactor → use ``history_repository`` |
| partner/curiosity/curiosity_engine.py | 70 | walks working_dir for each task | refactor → use ``code_repository`` |
| partner/evolution/code_knowledge.py | 200, 526, 573 | bulk indexing (bounded by root) | acceptable as **maintenance bootstrap**; production reads use ``code_repository`` |
| partner/evolution/code_learner.py | 730, 784, 857, 953 | bulk indexing (bounded by root) | same as above |
| partner/evolution/knowledge_acquisition.py | 641 | bulk acquisition | same |
| partner/evolution/report_summarizer.py | 13 | per-task directory scan | refactor → use ``memory_repository`` |
| partner/knowledge/content_tools.py | 600 | content indexing | same as code_knowledge |
| partner/knowledge/research_guardrails.py | 1315 | guardrail evaluation | refactor → use ``document_repository`` |
| partner/knowledge/research_memory.py | 485 | memory indexing | acceptable as bootstrap |
| partner/runtime/artifact_checks.py | 101 | artefact snapshot | bounded by ``state/`` root |
| partner/skills/external_agent_skills.py | 282, 336 | skill discovery | refactor → use ``document_repository`` |
| partner/stage_report.py | 366 | project directory scan | refactor → use ``DynamicProjectRegistry`` |
| partner/tools/file_ops.py | 29 | file discovery | refactor → use ``code_repository`` |
| partner/tools/screen_archive.py | 36 | archive scan | bounded by archive dir |
| partner/utils/file_resolver.py | 144 | workspace resolution | acceptable |
| partner/workspace/workspace_manager.py | 180 | workspace scan | acceptable |
| partner/world_model/server.py | 301 | session scan | out-of-scope for this M0-M3 pass |
| partner/agents/wrappers/pocketflow_wrapper.py | 98 | task generation | bounded by task root |
| partner/agents/wrappers/cytobridge_wrapper.py | 33 | wrapper output scan | bounded |
| partner/cli/world_model_cli.py | 358, 452 | CLI session scan | acceptable |
| partner/adapters/wsl_bridge.py | 112 | bridge discovery | acceptable |
| partner/index/resource_catalog.py | 60 | bootstrap full-tree | **maintenance only** |

## 3. Refactor plan

The hot-path items above are NOT being silently allowed to persist
unbounded reads.  The next sprint will route them through the indexed
layer; the pass is staged so that every refactor lands with a unit
test that exercises the indexed read against a representative
fixture.  The full list of unit tests to add is in
``docs/operations/m0_m3_runbook.md`` § I.

For now, each call site is annotated with ``# TODO: route through
partner/index/<X>_repository.py`` so reviewers can find them.

## 4. Acceptance gate

Before claiming any benchmark / production result, the verification
pass must:

* Confirm the indexed layers are populated (refresh_resource_indexes.py).
* Confirm no production Event path traverses /mnt/e outside the
  maintenance hooks.

The next verification pass will run
``grep -rn "os.walk" partner/events partner/core partner/runtime``
and assert empty.
