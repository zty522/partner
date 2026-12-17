# Partner Repository Working Contract

This repository treats documentation, execution evidence, and state contracts as product code.
Every human or coding agent working here must follow this file.

## Desktop-first general Agent Harness (2026-12-17, supersedes web-only entry)

- ADR: `docs-local/decisions/0120-desktop-first-general-agent-harness-v1.md`; plan: `docs-local/handoff/desktop_harness_v1_plan.md`; branch `feat/desktop-harness`.
- **Positioning**: a local-first, general Agent Harness (like DSH/Codex): workspace/tools/CUA, native async sub-agents with parent approval, data/eval/safety, remote extension, Windows install. Do **not** market self-evolution in README/UI/title/first screen/primary nav; keep RSI/evidence lab as a secondary/experimental entry (`/improve` → 实验) and internal routes only in `docs-local/`.
- **Local first / remote optional**: desktop launch starts the local core; local use must not require a remote Partner service; remote must be explicitly connected, loopback-only + authenticated, with explicit errors (never silent fallback), and separate workspace/data.
- **Reuse, don't fork**: keep Web/executor separation, TaskGraph/EventFlow, `manual_stable`, single instance `01`, append-only bubbles, lifecycle/evidence_gate, and the existing C# PartnerApp shell; do not add a second runtime, database, or Electron shell without an ADR.
- **Native sub-agents only**: sub-agents must use Partner's own runtime/session/tool/permission mechanisms; never wire DSH/Codex/Claude Code/ACP as sub-agents. Parent turns must not block on children; completion requires explicit parent approval (high-risk actions still need human approval); parent approval/cancel/spawn are audited; `wait_agent` is optional/explicit.
- **Three bases** (`partner/data_platform`, `partner/eval_platform`, `partner/safety`) are real subsystems with APIs, data flow and tests; the external evidence-gate adapter slot is left empty in this version (no external verdict package/path is wired; `available=false`, verdict `inconclusive`; never inline verdict/audit rules).
- **Operational honesty**: Windows real-machine install/upgrade/uninstall, code signing, auto-updater, OS-level sandbox limits and any unverified gap must be listed explicitly; never claim unverified side effects.
- **Commit/CI**: small commits on the feature branch; no push unless the owner explicitly asks in the current turn; full `bash scripts/ci.sh` green; prepush check before any push.

## Product surface (2026-12-07 baseline; entry updated 2026-12-17 above)

- **The desktop app (PartnerApp, WinForms + WebView2, `partner-win` on Windows) is the only user entry.**
  It starts the local Partner core (local workspace/state/logs/CUA bridge/WebView2) and loads the local UI.
  The local web console (`http://127.0.0.1:8765/`, served by `partner/web/`) is an **internal renderer /
  fallback interface only** (loopback); remote Partner is an **optional, explicit extension** via
  `partner/web/host_api.py` / `PartnerHostClient` (loopback + SSH tunnel/authenticated channel).
  Do not add a second user entry point or keep two competing entry contracts; QQ bot, social-video
  publishing and user-visible multi-instance selectors remain removed.
- Since 2026-12-08 the product separates the **web front end** from **Job execution**: the web
  process serves the chat/workbench UI and JSON API (chat answers run in background threads), while a
  separate supervised worker process (`scripts/runtime/run_instance_native_runtime.py` plus N x
  `python -m partner.runtime.shared_worker`) executes Event Flow Jobs. Restarting or closing the web
  console never interrupts running Jobs; restarting the workers never interrupts the UI. Do not move
  Job execution back into the web process as the default (`--with-executor` is a debugging fallback).
- Start/stop/status with `scripts/runtime/partner_start.sh`, `partner_stop.sh`, `partner_status.sh`;
  boot persistence is crontab `@reboot` + `*/2` health check via `partner_boot.sh` (CPU-3 has no
  working `systemctl --user`). One fixed instance (`01`) runs under one workspace.

## Single-entry design (2026-12-08, later that day)

- There is exactly one user entry: the chat page at `/`. A message is routed automatically;
  `direct_answer` is the ordinary conversation path. Do not add a second page, a manual
  "chat vs work" switch, or a separate workbench route (`/work` redirects to `/`).
- The cycle exit route has only two values: `continue` / `complete`. Learning, report generation
  and waiting are plan/flow concerns, not route values. Completing a round never spawns a PDF
  report job unless the caller explicitly asks (`execution_constraints.report_pdf is true` or
  `mode == "report"`).
- Assistant bubbles are append-only: a work bubble keeps a collapsible step trace
  (`extra.steps`: timestamp / label / detail) and its final text is written once at the terminal
  state. Never overwrite an earlier bubble; never drop the trace.
- `project_iteration_max_rounds` defaults to 3; raising it requires a config change plus evidence.

## RSI public assets (2026-12-10)

- `docs/rsi/**` and `benchmark/**` are **public, committed, GitHub-publishable** RSI assets:
  contracts/interfaces, evolution protocol, knowledge, and deterministic benchmark tasks.
- `docs-local/**` and `benchmark/local/**` are **local-only** (gitignored): current status,
  handoffs, sprints, audits, raw experiments, recordings, private/user data.
- Public docs are generated-verified: run `python tools/build_docs_catalog.py` after editing
  front matter; `scripts/check_docs.py` (in CI) rejects stale catalog, broken links, oversize docs,
  and secret patterns. Never put user conversations, credentials, internal hostnames or absolute
  private paths into `docs/rsi/**` or `benchmark/**`.
- RSI knowledge (`docs/rsi/knowledge/**`) is written only through the `knowledge.publish` gate.

## Required reading order

0. `docs-local/decisions/0120-desktop-first-general-agent-harness-v1.md` + `docs-local/handoff/desktop_harness_v1_plan.md` — desktop-first / general Agent Harness contract (2026-12-17).
1. `docs/README.md` — public RSI/evidence contract index (experimental assets)
2. `docs-local/current_status.md` — current working state (local)
3. `docs-local/handoff/reading_order.md` — local handoff reading order
4. The architecture/project documents selected by `docs-local/catalog.yaml`
5. `docs-local/architecture/event_flow_placement.md` — before adding or moving any Event handler or Event Flow definition
6. Relevant tests and implementation files

Historical sprint documents are evidence, not current truth. When documents conflict, prefer the
non-deprecated document with the highest authority and newest `updated_at` in `docs-local/catalog.yaml`.

## Non-negotiable completion rules

- The production compatibility mode is `runtime.mode=manual_stable`: an ordinary user message remains a sole bounded task trigger.
  It must produce an immediate receipt, one bounded plan, visible start/finish for every real step,
  and a truthful final result. Separately, `runtime.instance_native_autonomy=true` may authorize
  the single instance to continue its own project from authoritative task terminals. It must use the state machine
  in `docs-local/architecture/instance_native_runtime.md`; Campaign, Research Loop, automatic iteration,
  self-heal and autonomous cron remain off.
- Never route a normal user message through a Campaign-specific fast path or replace its established
  message sequence with a report-only/fixed-template protocol. Shared infrastructure may be reused;
  the manual user experience is the compatibility boundary.
- A queue/log write is not message delivery. Delivery requires a runtime channel acknowledgment.
- File existence is not content quality. Validate format, substance, provenance, and user delivery.
- Writing a next step is not executing it. A next action must have an explicit state and execution receipt.
- Writing a reflection is not self-evolution. Evolution requires evidence, a testable hypothesis,
  an intervention, before/after verification, and a promote/reject/inconclusive decision.
- Project progress and Partner evolution are separate ledgers. Neither may count as the other.
- A vision-model description is probabilistic evidence. Browser success also requires deterministic
  DOM/control/runtime evidence.
- Work and communication are one loop. Campaign fast paths must preserve user-visible started/executed/finished
  progress receipts; a final PDF alone is not an acceptable user experience.
- Machine JSON and user reports are different products. Reports must use the project's domain structure and
  conclusions; do not wrap every result in one shared prose template or paste raw JSON as the report body.
- A previously verified good behavior must be preserved in canonical docs and regression tests before a new
  optimization, model, scheduler, or deterministic shortcut can replace its path.
- Do not claim an external side effect, login, foreground window, publication, or delivery without
  evidence from the system that performed it.

## Change protocol

- Preserve user changes and historical records.
- Prefer small modules and declarative protocols over new instance-specific branches in
  `partner/mind/executor.py`.
- A production behavior change requires focused tests, proportional regression tests, and a documentation update.
- Self-generated production changes begin as candidates. Promote only after validation; regressions must be rejected or rolled back.
- Never expose API keys, access tokens, private QQ identifiers, cookies, or credentials in logs, tests, or documents.
- The product runs a single fixed instance (`01`). Do not add per-instance branches or new
  user-visible instance selectors; worker concurrency is internal (`shared_worker --slot-index N`).

- Production long-running project work is completion-signal driven. Campaign-era orchestration, QQ/CLI entry
  points and social-video publishing were removed on 2026-12-07; do not reintroduce them. The desktop app
  (2026-12-17 ADR 0120) is the single user entry; local web is its internal renderer/fallback, remote is an
  optional extension. Process uptime, heartbeat, a written next step, or one passing task is not a
  continuous-run result.


- At the end of a long project round, produce a final report through the desktop/local UI and record
  delivery failure honestly.

## Source control (public repository)

- `zty522/partner` is a **public** repository. Push only when the owner explicitly asks in the
  current turn; a push without that ask is a contract violation.
- Before **every** push run `scripts/security/prepush_check.sh`. Its pattern list lives in
  `~/.partner_private_patterns` (never committed); it scans the trees, commit messages and ref
  names of the outgoing commits only, and a non-zero exit blocks the push. The tracked
  `.githooks/pre-push` hook invokes it (`git config core.hooksPath .githooks`).
- Never commit `.env`, API keys/tokens, internal hostnames or absolute cluster paths, or
  third-party usernames. Sanitize public snapshots with
  `scripts/security/sanitize_public_snapshot.py`.
- `docs/rsi/**` and `benchmark/**` are public assets and are pushed with code (after sanitization);
  `docs-local/**` and `benchmark/local/**` remain local-only and are never pushed.
- Keep commits small and scoped to one concern; never `git add -A` while another agent has
  in-progress edits in the same tree.

## Required records

- Project rounds produce an `IterationReceipt` and explicit `NextAction` states.
- System defects produce an `IssueRecord`.
- Evolution attempts produce an `EvolutionExperiment` and `PromotionDecision`.
- Context selection records document IDs, reasons, versions, and token/character budget usage.
- Important architecture decisions are recorded under `docs-local/decisions/`; public-safe ADRs are
  copied (sanitized) to `docs/rsi/adr/`.
- The single instance run produces durable state under the workspace root plus append-only native
  transition events. The Campaign records (CampaignState, WorkItem, InstanceLease, CampaignReport) are
  historical; new work does not create them.

See `docs-local/handoff/change_protocol.md` and `docs-local/handoff/verification_rules.md` for the full workflow.


## Production read discipline

The runtime uses a SQLite-backed indexed resource layer for jobs,
history, documents, code, memory, artifacts, and external sources
(see `docs-local/architecture/indexed_resource_access.md`).  When a
production Event needs history, knowledge, code, or docs:

1. Prefer the indexed query (the `partner/index/*_repository.py`
   APIs) over re-reading the underlying JSONL / project tree.
2. Allow direct point reads of files when the caller already knows
   the path and the file is small (catalogued YAML, a one-shot
   source file, etc.).  Bounded, audited direct reads are not the
   same as full-tree walks.
3. Full-tree scans only happen in `index.bootstrap`,
   `index.apply_changes`, `index.reconcile`, `index.health_report`,
   `index.rebuild`, and other dedicated maintenance flows.  They
   are not invoked from regular Events.
4. Every read that goes outside the indexed layer is paired with a
   `ReadPlan` and a `ReadReceipt` so that budget compliance is
   auditable.

This rule applies to user-facing flows as well as Hermes / Codex /
automated tooling.  See the daily ledger for the rationale and
limits.

## Public-release hygiene (2026-12-08)

See "Source control" above: public repository, mandatory `scripts/security/prepush_check.sh`
before every push, secrets/internal paths/third-party names never committed.


## Single-entry turn pipeline and executor (2026-12-09)

- Every user message goes through one path: `POST /api/turn` creates one Job
  (`intent_contract.entry = "turn"`). The executor runs exactly **one** entry-decision
  model call (`partner/runtime/entry_decision.py`) before any Flow:
  - `direct_answer`: the Job completes immediately with `metadata.turn_reply`; the bubble
    becomes a chat answer (`extra.kind = "chat"`). No Flow runs.
  - `project_iteration`: the decision's plan is stored as
    `intent_contract.precomputed_plan`; `project.plan_propose` reuses it with
    `model_calls: 0` and the Flow continues.
- `mode` is limited to `direct_answer` and `project_iteration`
  (`partner/application/models.py::PUBLIC_MODES`); unknown modes return 400.
  The instance is fixed to `"01"`.
- Job execution runs in **one executor process** (`scripts/runtime/run_executor.py`,
  `partner/runtime/executor.py`). Concurrency is configurable
  (`PARTNER_EXECUTOR_CONCURRENCY` / `runtime.executor_concurrency`, default 2, max 16).
  Do not reintroduce a fleet of worker processes or user-visible worker counts.
  The local UI/web process stays separate from the executor so restarting the UI never interrupts a Job
  (desktop launch starts both as the local core).
- Terminology lives in `docs-local/architecture/glossary.md`; keep it current when adding
  scheduling concepts.
