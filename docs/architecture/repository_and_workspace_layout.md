# Partner repository and workspace layout

Updated: 2026-09-28

## Source repository `~/partner`

| Path | Role | Retention rule |
|---|---|---|
| `partner/` | Installable Python product package. `pyproject.toml` exposes `partner.cli:main` and `partner.manager:main`. | Source of truth; never merge into operator scripts. |
| `scripts/` | Categorized command entry points: `runtime/`, `messaging/`, `campaigns/`, `governance/`, `migrations/`, `integrations/`, and `benchmark/`. | Keep thin; reusable behavior belongs in `partner/`. |
| `benchmark/` | One benchmark tree. Reliability checks are grouped by subsystem; `studies/` stores protocols, expected-run specifications, fixtures and effect studies. | Local research asset; gitignored by current policy. |
| `shells/` | Supported launch shells and frontend packaging. | Product source. |
| `deploy/` | Linux service templates for persistent instance and campaign processes. | Keep only templates used by current launchers. |
| `docs/` | Architecture, operation and evaluation records. | Local design record; gitignored by current policy. |
| `share/` | Invalid in the source repository. | Runtime-generated evidence belongs in the workspace and `/share/` is ignored. |

`THIRD_PARTY_NOTICES.md`, `NOTICE.md` and `third_party/` were removed because Partner does not bundle those projects' source. Optional external agents remain integrations configured by manifests.

## Why reliability checks remain inside benchmark

The former `tests/` tree did two jobs: ordinary regression checks and admission gates for autonomous self-evolution. A performance benchmark cannot replace those pass/fail contracts. They now share one physical `benchmark/` tree:

- subsystem directories contain deterministic checks for execution, evidence, isolation and delivery correctness;
- `benchmark/studies/` answers whether a candidate causes a measurable improvement;
- self-evolution may only promote a candidate after both its frozen reproducer and independent reliability checks pass.

Pytest collects `benchmark/` but excludes `benchmark/studies/` from implicit discovery. Study runners are invoked explicitly.

## Runtime workspace `~/partner_workspace`

| Path | Role | Action |
|---|---|---|
| `config/` | API, instance and runtime configuration. | Keep. |
| `instances/` | Per-instance identity, dialogue and local work files. | Keep; do not merge instances. |
| `projects/` | Real project state and research artifacts. | Keep. |
| `state/` | Authoritative jobs, Event/Flow streams, indexes, benchmark receipts and settlements. | Keep; compact through an indexed migration, never ad-hoc deletion. |
| `share/mind/governance/` | Cross-run memory, cognition shadows, experiments and governance ledgers consumed by Events. | Keep. |
| `share/mind/governance/context_manifests/` | Audit manifests recording which bounded context was supplied to an LLM call. | Keep in workspace; never copy to repo root. |
| `external/` | Material for active learning and checked-out external code. | Keep source; remove generated scratch files only. |
| `benchmark_data/` | Stable datasets used by benchmark protocols. | Keep. |
| `files/` | Stable outgoing/working attachment paths used by QQ history and delivery fallback. | Keep at root. |
| `logs/` | Current service logs. | Keep; rotate with a service-aware policy. |
| `partner/runtime/frozen/` | Current frozen repository snapshot used by self-evolution comparisons. | Keep while referenced by current experiments; clean only through experiment retention. |
| `archive/` | Date-stamped legacy layouts and completed migrations. | Keep with a manifest. |

The 2026-08 `conversations/`, singular `log/`, and workspace-local `scripts/` were moved to `archive/legacy_layout_20260928/`. Generated `_execute_code.py` scratch files and the empty `state/application/jobs.sqlite3` placeholder were deleted. The canonical job state remains the indexed Event Runtime/JSON repository under `state/`.

## Deploy directories

`deploy/partner-instance-native.service` runs a persistent Partner instance. `partner-campaign@.service` is read by `scripts/campaigns/partner_campaign.py` for bounded campaigns. The unreferenced Sprint 18 service template was removed; sprint names must not become permanent deployment architecture.
