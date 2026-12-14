# Changelog

## [1.3.98] - 2026-12-14 (Minimal home, top-aligned first turn, multiline evolution input)

- empty home shows only the brand icon and the two product lines; feature cards and
  example questions were removed.
- new conversations start with the first user message at the top of the thread.
- self-evolution request input is a wrapping textarea (Enter inserts a newline).
- progress/recovery fixes from the previous iteration are included.

## [1.3.97] - 2026-12-14 (Conversation titles, title-only sidebar, quieter bubbles)

- new conversations get an LLM-written short title after the first user turn;
  sidebar shows title only (no preview/artifact count/runtime) with a rename icon;
  the conversation header subtitle was removed.
- bubble model labels removed; the trace toggle is an arrow only and internal
  event details are always visible; the "诊断" button is gone.
- trace/page no longer auto-scroll to bottom; event chain has inner spacing and
  the trace heading aligns with event rows.
- top-right evolution/system/new-chat/font controls share font size and height.

## [1.3.96] - 2026-12-14 (Chat auto-evolution continues; trace spacing; diagnostics label)

- chat-detected self-evolution requests carry conversation/message metadata, are
  authorized to apply after validation, and the queue appends the result back to
  the originating conversation when finished.
- event chain gets inner horizontal spacing; the ambiguous "诊断" toggle is now
  "内部事件"/"收起内部事件" and only appears when raw internal details exist.
- queue apply flag/metadata; docs/tests.

## [1.3.95] - 2026-12-14 (Self-evolution fixed Partner bubble width)

- user-requested self-evolution applied: user messages size to content, Partner
  work bubbles keep a fixed max width and stable box sizing so task-chain updates
  do not resize the bubble.
- history now shows no-production jobs as 未完成 and hides candidate-round child
  jobs; queue waits for the whole child lineage.

## [1.3.94] - 2026-12-14 (Recognize attempt flow; honest no-production outcome)

- `autonomous_evolution_attempt` Jobs are now treated as active self-evolution
  work, so queue/current status does not go idle while an attempt runs.
- queue/history rows whose Job completed without production_effective are shown
  as 未完成 instead of 已完成.
- child candidate rounds remain filtered from user history.

## [1.3.93] - 2026-12-14 (Queue waits for child lineage; hide child history)

- a root self-improvement Job can complete while its autonomous/self_evolution
  child still runs; queue finalize now waits until the whole lineage is idle and
  never starts a second entry concurrently.
- candidate-round child Jobs are filtered from user-facing history.

## [1.3.92] - 2026-12-14 (Conversation self-evolution auto-detection)

- normal chat messages that explicitly ask Partner to evolve itself (self-evolution
  keywords or a Partner/工作台 + presentation target with an action) are detected by
  the feedback observer and enqueued as `auto` in the single-process queue.
- tests for detection and auto enqueue; docs.

## [1.3.91] - 2026-12-14 (Queue tick serialization/dedupe)

- web and worker could both tick and submit the same queued request; tick now
  takes an flock around finalize/start, active job prioritizes running over
  queued, and history dedupes auto child jobs by request text.
- queue worker start detection no longer matches the launcher shell.

## [1.3.90] - 2026-12-14 (Single-process evolution queue + merged history)

- console input sits under current status and only has 发送; no start button.
  Requests queue when a Job is active and auto-start when idle.
- new `state/evolution/queue.json` + dedicated `run_evolution_queue.py` worker
  serialize all self-evolution jobs; auto-detected requests enqueue too.
- panel merges records and instructions into one history: source, request,
  outcome, production effective; queue shows pending requests.
- backend/queue/UI tests; runtime scripts start/stop/status include the worker.

## [1.3.89] - 2026-12-14 (Trace-first bubble + styled table blocks)

- WorkBubble now renders the folded trace between the status header and the main
  answer (previously after artifacts), matching the requested reader order.
- Markdown table blocks from the self-evolution candidate get scoped styles.
- WorkBubble test updated to assert trace -> answer -> artifacts order.

## [1.3.88] - 2026-12-14 (Self-evolution applies Markdown table block)

- focused self-evolution candidate applied a real rich.tsx change: Markdown
  pipe tables render as a dedicated table block with a table-only copy payload,
  instead of being swallowed by paragraph RichText.
- isolated baseline/candidate build/tests and frozen replay passed; production
  apply retained, production_effective=true.

## [1.3.87] - 2026-12-14 (Reject runtime DOM layout hacks in candidates)

- a candidate moved the trace with document.querySelectorAll + style.order and
  passed build/tests; this is brittle and not structural. Frontend static gate
  and critic now reject runtime DOM reordering and require JSX changes.

## [1.3.86] - 2026-12-14 (Self-evolution applies a verified production change)

- first end-to-end self-evolution success: explicit user request → target →
  candidate → critic accepted → isolated baseline/candidate → frontend
  build/test + frozen replay → feature_validated → production apply → retained.
- applied production changes: WorkBubble trace defaults collapsed; top bar title
  no longer mentions backend location.
- benchmark gate path/read and runtime-evaluator boundary fixes made retention
  possible; records mark production_effective truthfully.

## [1.3.85] - 2026-12-14 (Runtime verify ignores natural-language evaluator)

- user issues carry a prose `independent_evaluator`; runtime_verify treated it as
  an executable evaluator, failed with "evaluator command outside frozen pytest
  boundary", and rolled back an otherwise verified patch. Only pytest commands
  are passed; the frozen reproducer is the real post-apply check.

## [1.3.84] - 2026-12-14 (Robust benchmark gate lookup in rollback)

- child/parent working dirs differ, so the passing benchmark gate was still not
  found during rollback. It now searches the working dir, the job work dir, and
  recent work-dir gate files before deciding to roll back.

## [1.3.83] - 2026-12-14 (Rollback reads the passing benchmark gate)

- benchmark gate writes under ctx.working_dir while rollback read only
  directory(ctx); a passing gate looked missing and the verified production
  patch was rolled back. Rollback now checks both locations.

## [1.3.82] - 2026-12-13 (Benchmark gate uses real repo/test paths)

- benchmark_gate used cwd `"~/partner"` (literal, unexpanded), a nonexistent
  interpreter, and two benchmark paths that do not exist in this checkout, so
  every verified frontend candidate was rolled back. It now uses the repo path,
  sys.executable, and the first existing real suite.

## [1.3.81] - 2026-12-13 (Frontend replay test resolves production repo)

- runtime replay copies the frozen test outside the repo; its ROOT used
  `__file__` and looked for a nonexistent frontend dir. It now resolves
  PARTNER_REPO/cwd first, so post-apply build verification can pass and the
  candidate is not rolled back incorrectly.

## [1.3.80] - 2026-12-13 (Frontend test plan declares subprocess isolation)

- deterministic frontend plan omitted `subprocess_isolation`, so freeze marked
  the experiment diagnostic-degraded and production apply was refused.  The plan
  now declares subprocess isolation explicitly.

## [1.3.79] - 2026-12-13 (Detect accepted child compare for production apply)

- outcome settle checked only node-output compares; the child's accepted
  comparison lives in `final.decision.comparisons`, so accepted candidates were
  not applied. It now inspects both and locates the attempt isolate/freeze under
  the job's evolution dir.

## [1.3.78] - 2026-12-13 (Apply accepted verified self-evolution candidate)

- the self-improvement parent previously only recorded an accepted child; it now
  applies the frozen candidate to production when the child compare is
  qualified/feature-verified and the request authorized evolution_apply, then
  runs runtime verification and marks production_effective truthfully.
- outcome-settle timeout raised for the real build/verify work.

## [1.3.77] - 2026-12-13 (Frontend feature verification/promotion + apply authorization)

- a user-requested frontend feature has no pre-existing failing behavior test;
  when the isolated baseline and candidate both pass the frozen frontend
  build/test suites and no regression, compare marks it `feature_validated`
  (not a repaired defect) and release-qualified.
- console self-evolution authorizes apply for this verified path, so a verified
  frontend candidate can reach production.

## [1.3.76] - 2026-12-13 (User-request candidate may be a nonempty target subset)

- for explicit user product-change requests, a candidate may target any nonempty
  subset of design targets; omitted targets are suggestions, not blockers, so a
  valid minimal frontend patch can enter isolation instead of being rejected
  because the design listed an already-correct or unneeded file.

## [1.3.75] - 2026-12-13 (Standalone regression test for frontend candidates)

- frontend deterministic contract picked a scenario-workspace test that imports
  a local config_loader and fails collection in the frozen repo.  Regression
  selection now skips scenario/workspace tests and uses a standalone benchmark
  regression that actually runs.

## [1.3.74] - 2026-12-13 (Candidate JSON/frontend static gate)

- candidate model can return a valid JSON object followed by trailing JSON;
  accept the first complete object instead of failing `expected a JSON object`.
- frontend edits skip Python compile/undefined-name checks; old-snippet and real
  npm build/test are the gates.

## [1.3.73] - 2026-12-13 (Candidate target_files + subset acceptance)

- candidate output now deterministically records target_files from its edits;
  frontend critic previously rejected every candidate because the field was
  absent.
- for explicit user change requests, a candidate may edit a subset of design
  targets when reason explains the omitted file is already correct.

## [1.3.72] - 2026-12-13 (Frontend deterministic test plan satisfies freeze)

- freeze required the design's speculative expectation names to appear in the
  deterministic frontend plan, rejecting before candidate generation.  The
  deterministic build/test contract now supplies its own bound expectations.

## [1.3.71] - 2026-12-13 (Freeze keeps the partner.workspace package)

- freeze's ignore pattern `workspace` also excluded the real Python package
  `partner/workspace`, so isolated preflight failed importing
  `partner.projects.project_state`; the pattern is removed so frontend/Python
  candidates can run tests in the frozen copy.

## [1.3.70] - 2026-12-13 (Deterministic frontend build/test contract)

- frontend targets now use a deterministic frozen pytest overlay that runs
  `npm run build` and `npm test -- --run` in the isolated repo, instead of an
  oversized LLM test-generation call that repeatedly timed out.
- expectations are machine-bound to the two frontend test functions; existing
  regression test is selected from the real catalog.

## [1.3.69] - 2026-12-13 (Cap test-generation context for frontend candidates)

- frontend test generation embedded three full source files (48k chars each),
  causing repeated model-call timeouts. Context per file is now 12k chars and the
  existing-test catalog is capped, keeping the request within budget.

## [1.3.68] - 2026-12-13 (Cap frontend design targets to patch contract)

- frontend design selected five files, exceeding the one-to-three-file candidate
  patch contract and producing an oversized/slow test context. target consistency
  now keeps the top three targets and rewrites design/design_confirm accordingly.

## [1.3.67] - 2026-12-13 (Self-evolution source inventory prioritizes frontend)

- design source inventory now puts frontend presentation sources first (up to 80
  TSX/TS/CSS paths) before Python paths, so a user presentation request can
  actually select a frontend target instead of receiving an empty frontend list.
- test for frontend inventory presence.

## [1.3.66] - 2026-12-13 (Frontend candidates enter self-evolution isolation)

- self-evolution patch boundary now allows controlled frontend sources
  (`partner/web/frontend_src/src/**/*.{tsx,ts,css}`), not only `partner/**/*.py`.
- freeze keeps frontend sources and links the controlled node_modules; test
  generation is instructed to run real `npm run build`/`npm test` via Python
  pytest for frontend targets; production runtime verify rebuilds frontend.
- design gets a bounded source inventory + frontend inventory for explicit user
  requests with no preselected target; target consistency accepts frontend files.
- tests for frontend safe_source boundary; docs/changelog.

## [1.3.65] - 2026-12-13 (Explicit user change request is a self-evolution target)

- improvement opportunity assessment now detects an explicit user request to
  change Partner's own product behaviour and creates an `origin=user_instruction`
  opportunity before system-regression/self-check fallbacks.
- experiment_request turns that opportunity into a hard-gated issue carrying the
  user request, reproducer and evaluator, so the autonomous child cannot substitute
  an unrelated timestamp/regression issue.
- tests for detection and issue construction; next stage extends the isolated
  patch/test boundary to frontend presentation files.

## [1.3.64] - 2026-12-13 (Readable self-evolution records)

- evolution console redesigned around what users need: current status, records,
  and the user's own instructions.  Removed cycle counts/daily budget,
  daemon owner/lease, raw timeline, candidate backlog JSON, external knowledge
  candidates, IDs and English internal terms.
- records derive outcome from the actual Flow (child failed / production_effective
  false => 未完成), not just Job completed; summaries are cleaned natural language.
- evolution_snapshot exposes a `self_evolution` projection; instruction feed shows
  submitted/running/completed/failed state.
- latest user self-evolution instruction was triggered and monitored: it reached
  the autonomous-evolution candidate/test path but did not produce a landed fix
  (`未完成`); no production change was applied.
- docs/web-evolution-console.md; frontend rebuilt/tests.

## [1.3.63] - 2026-12-13 (Duplicate backend chip removed; evolution delivery channel)

- remove the top-right backend chip; the sidebar footer already shows the server.
- evolution console instruction submission now uses the supported `web` channel,
  fixing `unsupported delivery channel: 'evolution'` in the self-improvement Job.
- docs/changelog.

## [1.3.62] - 2026-12-13 (Evolution instructions actually start a job)

- root cause of "no reaction": the console only appended instructions.jsonl; no
  daemon consumed it and the default daemon cycle only refreshed a backlog.
- `instruct` now records the instruction and submits a real
  self_improvement_cycle Job (autonomous evolution path), with an active-job
  guard; `run_now` submits the latest pending instruction when present.  The
  console notice shows the submitted job id.
- readability: evolution overview, long instructions collapsed, lists capped and
  scrollable.
- docs/changelog; backend/frontend tests.

## [1.3.61] - 2026-12-13 (Workspace task prompt/artifact/verify closure)

- workspace-task prompt now forbids writing deliverables into the runtime audit
  dir or state/event_runtime; the real project root is the only writable task
  workspace.
- verified workspace probes: declared `【业务产物】` files are accepted even when
  artifact_checks classifies a markdown report as supporting document; limitation
  text like "未运行项目" no longer marks a file task as simulated.
- artifact registration uses declared/all checks so the workspace file appears
  as a downloadable artifact.
- real retest: Partner now reads repo root, README, writes probe at project root,
  verify=true, 1m01s, artifacts=2.

## [1.3.60] - 2026-12-13 (Workspace task mode + file-task verify)

- current-workspace tasks resolve to the process project root instead of the Job
  sandbox, while keeping the shared-tree boundary; executor-declared workspace
  artifacts are registered by exact artifact_checks paths.
- verify recognizes `file_task`: new readable artifacts, hashes, contract/root
  are enough; no business metric or scientific claim required, and the final
  summary no longer appends a contradictory "no verifiable business data".
- docs/workspace-tasks.md; tests for detection/resolution.

## [1.3.59] - 2026-12-13 (Layered work bubbles, sidebar status, provider seam)

- work bubble layers: status header, answer/findings, execution summary
  (sources/artifacts/events/failures/verified), typed context blocks, source and
  artifact cards (created time + verified), folded process trace with an optional
  developer diagnostic mode exposing raw event types.
- running phase is humanized (collect/analyze/verify/compose/...); sidebar
  conversations show running/done/error, artifact count and elapsed time.
- execution projection carries answer/findings/sources/artifacts/execution/context.
- retrieval provider seam (`adapters/search_providers.py`) with readiness,
  provider selection and uniform receipts; arXiv/OpenAlex/Crossref stats are
  exposed as provider_receipts.
- docs/changelog; frontend rebuilt.

## [1.3.58] - 2026-12-13 (Copyable bubbles, result-first bubble order, human trace)

- every chat bubble has a copy action outside the bubble; it copies answer,
  findings and source links, never execution trace, internal event names or the
  artifact appendix.
- work bubbles are result-first: answer -> findings -> sources -> artifacts ->
  collapsed process trace; completed runs already start folded.
- trace details no longer print raw event types; users see human stage labels,
  with failure details left to the run record.
- frontend rebuilt; tests for copy content and new order.

## [1.3.57] - 2026-12-13 (Continuation queries: no job ids/hashes; CJK request scope)

- continuation retrieval was extracting a job-id fragment (`f7eaacc0b28441d`) as the
  arXiv query because the request contains previous evidence paths.  Query
  extraction now rejects file names, URLs, job/event/artifact ids and hex/hash
  tokens, and can use the CJK request itself as project scope when no attachment
  excerpt exists, producing real English domain queries.
- docs/changelog 1.3.57; tests for noise tokens and CJK-request scope.

## [1.3.56] - 2026-12-13 (Metadata abstracts when full-text fetch fails)

- when a real provider (OpenAlex/Crossref) returns a paper but its landing page
  cannot be fetched, source_retrieve now saves the provider abstract as a
  `metadata_only` source with an explicit marker instead of dropping it and
  letting execute synthesize simulated candidates.
- real latest run had OpenAlex 5 kept but only 2 downloaded; this keeps the
  abstract evidence usable while remaining honest about not being full text.
- docs/changelog 1.3.56.

## [1.3.55] - 2026-12-13 (Human-readable evolution overview)

- Evolution console gains a natural-language overview before the technical
  daemon/candidate/applied/knowledge lists: current state, today's cycles,
  candidate/applied/knowledge counts; rest remains progressively disclosed.
- frontend rebuilt; docs unchanged.

## [1.3.54] - 2026-12-13 (Presentation contract: unbounded answer, source cards, Crossref fallback)

- no user-visible reply cap/truncation: removed compose_work_text body/summary/
  finalize text caps; research/project critic limit is effectively unbounded and
  must not compress a report into a status note; direct-answer 1500 cap removed.
- structured presentation: work_result now returns `presentation` with answer,
  findings, sources and artifacts; bubbles render findings + source cards before
  the artifact appendix; continuation/finalize/projection carry it.
- retrieval: source_retrieve adds Crossref fallback when arXiv/OpenAlex are empty
  or too thin, with provider stats/errors; docs presentation-contract.md.

## [1.3.53] - 2026-12-11 (Critic must not shorten research reports)

- real user turn (job_9e375ad08f204d19) had a long, substantive compose message but
  message_critic rewrote it into a 3-sentence status note because the static
  format rule still said "通常1至4句 / 超过400字必须精简".
- research/project/cycle-round critic prompt now explicitly forbids compressing a
  complete report into a short status message; it must preserve what was executed,
  what evidence was obtained, what is missing and limitations, and only shorten
  when the 2000-char limit is exceeded.
- docs/changelog 1.3.53.

## [1.3.52] - 2026-12-11 (Candidate evidence extraction for selector)

- candidate selector now extracts message/summary/evidence_refs/files from
  send/report/synthesize/handoff/execute for any candidate flow (active_learning
  has no execute/verify), instead of only verify/execute; real test showed the
  selector wrongly rejecting substantive candidates as evidence-free.
- candidate selector rounds skip external source_retrieve (they compare existing
  candidate receipts), avoiding a second off-topic retrieval in the comparator.
- tests/docs updated.

## [1.3.51] - 2026-12-11 (Candidate selector finds cross-flow candidates)

- real candidate-round acceptance test exposed that candidate selector lookup used
  related_jobs(..., flow_type='project_iteration'), while candidate Jobs ran
  active_learning, so all candidates were invisible and no selector was created.
- related_jobs now supports flow_type=None (no flow filter); candidate group
  lookup uses it.  Tests assert the cross-flow lookup.

## [1.3.50] - 2026-12-11 (Explicit multi-round budget from user text)

- start_work parses explicit "至少/连续/迭代 N 轮" requests into
  execution_constraints.max_rounds (2-10), so round_plan uses the multi-flow
  planner from the first round instead of the deterministic single-flow plan.
- this enables real candidate rounds when the user explicitly asks for multiple
  iterations; test for parser.

## [1.3.49] - 2026-12-11 (Continuation retrieval ignores artifact filenames)

- continuation intent contract carries attachment_excerpt, so the retriever can
  derive English project-scope queries without parsing the request text.
- source query extraction rejects file-like tokens (*.json/*.csv, URLs,
  job_/flow_/artifact_ ids); previously a continuation request containing
  previous evidence paths could turn `input_consumption.json` into an arXiv query
  and fetch off-topic finance sources.  Falls back to project-scope queries.
- docs/changelog 1.3.49.

## [1.3.48] - 2026-12-11 (Unbounded conversation paging + adjustable DSH font)

- GET /api/conversations is paginated (`offset`, `limit` 1-200) and returns
  `total`/`has_more`; the sidebar loads 50 at a time on scroll with a manual
  "load more" fallback, never caps the total, keeps loaded older pages on
  refresh, and shows the real total count.
- UI text stack matches DeepSeek Harness; default content size 16px (two steps
  above 14px), adjustable 10-22px via top-bar A-/A+ control persisted in
  localStorage; all explicit px text sizes scale through --font-scale.
- docs/web-conversations-and-font.md; tests for pagination metadata.

## [1.3.47] - 2026-12-11 (Reply-first, fewer artifact bubbles)

- research/project replies: critic limit 800 -> 2000; composer must put the main
  findings/evidence/limitations in the message body and may be more complete than
  the report; work-bubble text cap 2000 -> 6000 so long replies are not truncated.
- artifact policy: default bubble shows at most 2 readable reports
  (report_markdown/report_pdf); tables/figures/JSON only when the user explicitly
  asked for that kind.  Process/intermediate files stay in the run record.
- execute prompt asks for 1-2 user-readable final reports by default and keeps
  intermediate data out of user deliverables.
- tests for curated artifacts and message limits; docs updated.

## [1.3.46] - 2026-12-11 (Resolve full intent contract before retrieval scope)

- source_retrieve now resolves the full intent contract via intent_contract_of
  before reading attachment_excerpt/constraints; event inputs may carry a
  truncated `{ref, truncated}` payload, which previously made the CJK->English
  scope-query path silently fall back to the raw Chinese request.
- retrieval receipt exposes query_texts for auditing.
- real acceptance run 1/2 findings recorded in docs; source gate still needs a
  post-fix validation run.

## [1.3.45] - 2026-12-11 (Project-scope -> English retrieval queries)

- source_retrieve: when a CJK project scope has no usable English query terms, ask
  the current adapter for up to 4 English arXiv queries derived from the request +
  attachment excerpt (generic prompt, no topic dictionary), then run the normal
  relevance gate.  This fixes the real acceptance run where a Chinese ultrasound/
  biomechanics scope retrieved a finance tail-risk GP paper.
- docs/changelog 1.3.45; test for scope query parsing.

## [1.3.44] - 2026-12-11 (Multi-candidate rounds: fanout + selector)

- round_plan flows are no longer advisory: worker extracts up to 3 distinct
  registry-validated flows, creates one candidate Job per flow (same root chain,
  original request, attachment excerpt, prior evidence), waits for all candidate
  terminals, then enqueues one deterministic selector Job.  The selector compares
  candidate job/verify/summary receipts and must choose or explicitly reject;
  candidates never self-continue and the selector is capped to max_rounds=1.
- generic/no topic hard-coding; docs multi-candidate-rounds.md; tests for flow
  extraction, registry filtering, candidate enqueue and selector dedupe.

## [1.3.43] - 2026-12-11 (Notes provenance isolation for continuation planning)

- round_plan now filters notes by evidence provenance: universal notes (no
  evidence_refs) and notes whose evidence refs belong to any Job in the same
  root_event_id chain are kept; notes whose evidence belongs only to other jobs
  are excluded.  This prevents old project memories from steering a new
  project's continuation plan, without hard-coding topics.
- docs updated; tests for cross-project note exclusion.

## [1.3.42] - 2026-12-11 (Continuation bubbles + source admissibility gate)

- continuation visibility: executor writes terminal continuation rows to
  `state/evolution/continuation_outbox.jsonl`; the web read path projects them as
  assistant bubbles (steps/artifacts, `extra.continuation=true`), deduped by
  job_id, without rewriting append-only conversation storage.  Runtime no longer
  imports the web layer (no architecture cycle).
- source admissibility: before execute, `source_retrieve` rejects off-topic
  paper rows using query/project-scope Latin terms (attachment excerpt/request/
  queries), returns `admissibility=FAIL` if all are rejected, keeps explicit
  user URLs and title-less rows, and skips the gate for Chinese-only terms to
  avoid cross-lingual false positives.
- docs: source-admissibility.md + reply-and-continuation update; tests.

## [1.3.41] - 2026-12-11 (Substantive research replies + continuation context/rounds)

- research/project/cycle-round messages now have an 800-char critic limit (default
  240, direct/detailed 400) and the composer/critic must include main findings,
  key evidence and limitations in the message, not just artifact links.
- continuation rounds carry real round numbers (`intent_contract.round`) into
  round_plan, so plans persist to round_002/round_003 instead of always round_001.
- uploaded attachments are summarized into `intent_contract.attachment_excerpt`;
  continuation jobs collect attachments from the whole root chain, re-extract the
  excerpt and prepend it to the continuation request (round_plan/source_retrieve
  can see the project scope instead of only "继续上一轮").
- docs: interfaces/reply-and-continuation.md; known limitation: round_plan.flows
  remains advisory, no multi-child-flow/candidate execution yet.

## [1.3.40] - 2026-12-11 (Work bubble text projection + order/width fixes)

- bubble projection: `delivery_text` now falls back to the legacy run log when the
  session log only contains lifecycle events, so real delivery prose wins over
  machine artifact summaries; artifact summary prefers `report_markdown` and
  rejects raw JSON / `<tool_exec>` machine dumps.
- display-time repair: finalized work bubbles whose stored text is machine JSON
  are projected from the reliable delivery text on read (`extra.projection_repaired`),
  without rewriting append-only history.
- work bubble order is now trace chain -> reply -> artifacts; work bubbles get a
  full-width stack so collapsing the trace does not narrow the bubble.
- frontend rebuilt, Vitest 7 passed; new backend tests cover legacy delivery
  fallback, markdown priority and display repair.

## [1.3.39] - 2026-12-11 (Fix runtime status NameError + auto-lab empty candidate)

- `runtime/status_context.py`: added the missing `ResourceCatalog` import.  Prior
  project jobs with execution receipts caused round-2 continuation jobs to fail
  at `understand` with `NameError: ResourceCatalog is not defined`; reproduced
  from job `job_cd139c03c6734f32` and fixed.
- auto-lab guard: `start_lab(require_actionable_candidate=True)` refuses to
  create a lab when failure evidence has no concrete candidate.  Runtime
  auto-lab passes this flag, so a bare job failure no longer creates a lab job
  that immediately fails with `success_criteria must not be empty`.
- tests: runtime_status prior-job path, auto-lab no-candidate refusal.

## [1.3.38] - 2026-12-11 (Web chat file uploads)

### Added

- `POST /api/turn` now accepts `multipart/form-data` with up to 5 `files`
  (25MB each / 60MB total). Files are saved under
  `state/uploads/<conversation_id>/`, sanitized, and passed through
  `orchestrate_submit` as attachments into the Job/Event Flow.
- Chat composer has an `附件` button, selected-file chips with remove, and can
  send with attachments only; work bubble shows attachment count.
- backend tests for saving/limits/start_work propagation and multipart turn;
  frontend rebuilt and tests pass.
- public doc `docs/rsi/interfaces/web-upload.md`.

## [1.3.37] - 2026-12-11 (Observer visibility + explicit docs apply policy)

- `apply_policy(target)`: docs-local -> auto, docs/rsi -> approval, others reject;
  docs proposal apply uses this policy explicitly, so the subclass relationship
  does not imply identical permissions.
- observer visibility: `GET /api/runtime/observer`, `tools/observer_view.py`, and
  `observer_evidence_refs()`; runtime auto-lab now includes observer signal /
  observation refs in its evidence list so self-evolution can see them.
- tests: observer feed/evidence, auto-lab evidence includes observer, web endpoint,
  docs apply policy.
- docs updated.

## [1.3.36] - 2026-12-11 (Observer -> automatic docs candidate + approval queue)

### Added

- `observer_docs.py`: maps docs feedback to a known public docs target, auto
  generates a docs candidate (model title/body -> diff -> isolated docs
  build/check), and queues validated candidates in
  `state/evolution/docs_review/queue.jsonl`.  Public docs are never auto-applied;
  local observations are still auto-written.
- `tools/docs_review.py list|approve|reject`: approval queue for public docs
  candidates; approve applies+optionally commits, reject records the rejection;
  approval transitions are hash-chained.
- observer tick now accepts docs pipeline options; tests cover queueing,
  approve/reject, and that public docs file is not modified automatically.

## [1.3.35] - 2026-12-11 (Auto-lab enabled by default in runtime start)

- `partner_start.sh` now defaults `PARTNER_AUTO_LAB_RUNTIME=1` for web/executor
  (still overridable with 0). Failed non-self-evolution Jobs can trigger the
  budgeted self-evolution lab (2/day, 6h cooldown, apply_production=False);
  self-evolution jobs are excluded and no production change happens without the
  normal gates/approval.
- docs updated for the default/opt-out; small runtime wiring only.
## [1.3.34] - 2026-12-11 (Observer preferences personalize replies)

- feedback_observer: observed style/format preferences are recorded with
  consent=both (personalize+improve) so the user's own subsequent replies can
  follow them; needs/gaps/outcome feedback only authorize product improvement.
- preference runtime already reads consent_personalize, so this makes automatic
  observed preferences visible in the next turn's response style.
- test added; public observer doc updated.

## [1.3.33] - 2026-12-11 (Automatic feedback observer process)

### Added

- `partner/evolution/feedback_observer.py`: a separate background process beside
  web/executor scans completed conversation results, detects user feedback/needs/
  preferences, records governed signals (`source=feedback_observer`), appends a
  local `docs-local/observations/observer-YYYY-MM.md`, and routes change
  proposals; message-id cursor makes ticks idempotent.
- runtime scripts start/stop/status manage the observer; log at
  `logs/feedback_observer.log`, default 60s interval.
- tests: feedback categories, tick writes signal+local docs+proposal, idempotency,
  plain chat ignored.

Public docs/feature changes are still gated/approved; the observer only writes
local observation docs and proposals automatically.

## [1.3.32] - 2026-12-11 (Runtime wiring: feedback API, flags endpoint, opt-in auto-lab)

### Added

- `POST /api/feedback`: authenticated web feedback -> governed user signal
  (explicit consent/privacy; user scope from session; no auto product change).
- `GET /api/runtime/flags`: current cohort feature-flag config +
  `enabled_for_cohort`.
- executor terminal-failure hook: when `PARTNER_AUTO_LAB_RUNTIME=1`, failed
  non-self-evolution Jobs may trigger the budgeted auto-lab (2/day, 6h cooldown,
  apply_production=False; self-evolution jobs excluded).
- `rollout.list_flags`, `auto_lab.maybe_trigger_runtime_auto_lab`; tests for
  endpoint feedback/flags and runtime auto-lab opt-in/exclusion.
- public doc `docs/rsi/evolution/runtime-wiring.md`.

## [1.3.31] - 2026-12-11 (User-driven docs/evolution acceptance report)

- public report docs/rsi/evolution/user-driven-evolution-report.md: real
  user-signal -> docs route -> proposal -> isolated docs build/check -> approval
  -> applied commit 915f3f9; evidence path and hash-linked
  change/docs_proposed/change/docs_applied; capability map; reproduce commands;
  remaining risks.
- version bump only; no behaviour change.

## [1.3.30] - 2026-12-11 (Feature flags/cohort rollout, rollback drill, auto-lab budget)

### Added

- `rollout.py`: deterministic cohort/percentage feature flags
  (`state/evolution/feature_flags.json`), disable flag; `rollback_feature` combines
  approval applied -> rolled_back with flag disable and a rollback ledger; tests
  cover the drill and invalid states.
- `auto_lab.py`: trigger the existing self-evolution lab from real evidence with a
  daily budget (2/day) and 6h cooldown; starts lab with `apply_production=False`,
  records runs/evidence; tests cover evidence requirement, cooldown, daily budget.
- public doc `docs/rsi/evolution/rollout-and-auto-lab.md`.

## [1.3.29] - 2026-12-11 (Preference runtime + risk approval state machine)

### Added

- `preference_runtime.py`: only consent=personalize preferences are used;
  effective preferences merge defaults, produce expression style hints, and are
  applied to the turn contract (`user_preferences`, `response_style_hint`)
  without changing flow/profile/workstream.  Web turn reads preferences before
  creating the Job; message_compose adds a style-only hint to its prompt.
- `approval.py`: hash-chained state machine
  proposed -> approved/rejected, approved -> applied, applied -> rolled_back;
  invalid transitions rejected; rollback reason/evidence recorded.
- tests: preference merge/contract, approval happy path/invalid transitions.

## [1.3.28] - 2026-12-11 (Feature composite candidates)

### Added

- `partner/evolution/feature_candidate.py`: validate a multi-artifact feature
  (required code_patch + docs_patch; optional flow/tests/ui/config/skill/prompt),
  enforce code paths under partner/ and outside frozen layers, docs privacy,
  flow schema, high risk/approval/rollback.
- `stage_feature_candidate()`: apply all artifacts together in an isolated source
  tree (worktree or archive fallback), install flow definitions/index, run
  docs build/check and declared pytest, write
  `state/evolution/features/<id>/feature.json`, then clean up.  Nothing is
  applied to the production repo by staging.
- tests: required artifacts, frozen-path rejection, isolated staging.

## [1.3.27] - 2026-12-11 (Docs loop hardening + real user-need docs update)

- docs proposal now rejects an empty/unusable model body (one strict retry first)
  instead of appending a placeholder section; test covers it.
- empty-body attempt and the successful retry are both retained as receipts.
- real closed loop: consented signal "canary 失败回执在哪里看 / quality/stability
  怎么读" -> change router -> docs proposal -> isolated docs build/check -> approved
  apply -> commit `915f3f9` updating `docs/rsi/evolution/flow-canary.md`; evidence
  preserved under `state/evolution/user_docs_loop/loop_20261211-133312/` with
  hash-linked `change/docs_proposed` / `change/docs_applied`.

## [1.3.26] - 2026-12-11 (User signal -> docs proposal -> validation -> apply)

### Added

- `partner/evolution/docs_proposal.py`: the model writes only a title/body JSON;
  the system appends it to the target docs file, builds a unified diff with
  difflib, validates it through the isolated docs gate (catalog/build/link/privacy),
  and can apply it.  Public docs require explicit approval; docs-local can apply
  automatically; optional git commit.
- `tools/docs_evolve_once.py`: record consented signal -> docs route -> proposal
  -> validation -> apply/approve/commit; writes `change/docs_proposed` and
  `change/docs_applied` hash-linked events.
- docs candidates doc section + release/changelog 1.3.26.

## [1.3.25] - 2026-12-11 (Governed user signals + change router)

### Added

- `partner/evolution/user_signals.py`: preference/need/capability_gap/outcome
  feedback records with explicit consent scope, privacy level, user scope,
  evidence refs and hash-chained audit; summaries are redacted; only consented
  signals aggregate/route.  `aggregate_needs` requires min_count and a need_key.
- `partner/evolution/change_router.py`: maps signals to the smallest correct
  artifact (knowledge/docs/skill/prompt/flow/code_patch/feature/config/ui), with
  layer, risk level, approval requirement, quality criteria and rollback;
  heuristic first, optional model refinement, schema-checked; proposals are
  hash-chained in `state/evolution/change_proposals.jsonl`.
- CLI `tools/user_signal.py` and `tools/change_route.py`.
- fixed a heuristic false positive: "docx" must not be classified as docs.
- public doc `docs/rsi/evolution/user-signals-and-change-router.md`.

Demo (two consented users, need_key=export_docx): route produced a `feature`
proposal, high risk / approval required, rather than silently changing docs.

## [1.3.24] - 2026-12-11 (Statistical canary gate + docs candidates + old-git isolation fallback)

### Added

- multi-attempt canary now requires statistical stability for promotion:
  candidate ok-rate 100% and candidate median seconds <= baseline median seconds
  (attempts >= 2); single-attempt runs keep the previous best-of behaviour.
  `stability.stable_gate` records which gate was used; tests cover a best-of fast
  but median-slow candidate being inconclusive.
- `partner/evolution/docs_candidate.py`: docs-only candidates are validated by
  path/privacy rules, applied in an isolated source tree, and must pass
  `tools/build_docs_catalog.py` + `scripts/check_docs.py`; `docs_freshness_gate`
  checks behaviour changes carry docs updates.
- isolated source tree fallback for old git (this host has git 1.8 without
  `git worktree`): `git archive HEAD | tar -x` + GNU patch, used by composite and
  docs candidates; cleanup removes the tree.
- public doc `docs/rsi/evolution/docs-candidates.md`; changelog 1.3.24.

## [1.3.23] - 2026-12-11 (Flow self-evolution acceptance report)

- public report `docs/rsi/evolution/flow-self-evolution-report.md`: applied
  improvement (research_brief v1.1.0, canary 33.7%), robust rejections
  (quality-regression search candidate, lab e2e canary rejection), capability
  map, reproduce commands, and remaining risks.
- version bump only; no behaviour change.

## [1.3.22] - 2026-12-11 (Anti-reward-hacking: frozen evaluator/scenarios, negative knowledge, budgets)

### Added / fixed

- freeze boundary was silently ineffective: `_freeze_boundary_check` looked under
  `partner/events/governance/freeze_boundary.yaml` (missing) and always returned
  "no rule".  Fixed to `partner/governance/freeze_boundary.yaml`, so code
  candidates touching frozen paths are now actually rejected.
- frozen the behavioural evaluator and scenarios from self-evolution:
  `partner/evolution/flow_canary.py`, `flow_search.py`, `flow_code.py`,
  `benchmark/flow_canary/**`.
- negative knowledge: rejected/inconclusive flow candidates are fingerprinted and
  stored in `state/evolution/negative_knowledge.jsonl`; `flow_search` skips known
  bad candidates without spending canary budget.
- search budgets: at most 4 candidates and 3 attempts per search (hard reject on
  over-budget requests).
- canary receipts record stability metrics (median seconds, ok rate per side).
- tests: freeze boundary enforcement/protection, negative knowledge skip, budget
  caps, known_bad receipt field.

## [1.3.21] - 2026-12-11 (Real lab e2e: auto canary -> compare -> decision)

### Added / fixed

- explicit lab flow candidates are used directly (`candidate_propose` short-circuit
  for `flow_document`), instead of asking the model to invent another candidate.
- `_compare_flow_candidate` now treats the auto canary as machine evidence:
  rejected/inconclusive canary makes the comparison reject/inconclusive and
  carries `criteria_results.flow_canary` (baseline/candidate seconds, quality,
  evidence refs) into the promotion decision.
- lab supports `flow_canary_scenarios` so an e2e run can pin a scenario subset.
- adapter budget fix (exposed by the lab e2e): `execute_task(prompt, seconds=...)`
  falls back to `execute_task(prompt)` for adapters without `seconds`, instead of
  failing the execute node with TypeError.
- tests: adapter fallback, canary-aware flow comparison.

### Real lab e2e

`start_lab(... flow_definition=research_brief@1.2.0 (remove inspect),
run_flow_canary=True, flow_canary_scenarios=[research_brief_papers])` in an
isolated workspace:
- isolate auto-ran canary; decision rejected (baseline 42.79s vs candidate
  62.10s), so the flow candidate was not promoted;
- compare/decision carried the canary evidence and produced a rejected decision
  with rollback_required; no production apply.
- Evidence preserved at
  `state/evolution/lab_e2e/lab_20261211-125633/` (flow state, canary receipt,
  comparison, summary) and hash-linked `flow/candidate_validated`.

The lab run also exposed the adapter `seconds` TypeError and the need for a
longer event timeout for in-isolate canaries (env
`PARTNER_OLLAMA_DEEP_TIMEOUT_SEC=900` in the lab process); both are documented in
the run evidence.

## [1.3.20] - 2026-12-11 (Quality-first multi-scenario quick_action A/B + safe fallback)

### Added

- `evaluate_flow_ab()` now accepts multiple scenarios and compares quality first:
  retirement is recommended only when flow_b passes all scenarios, quality does
  not regress, and it is no slower; failed A/B runs are retried before being used
  as retirement evidence.  Attempt rows are kept in the receipt.
- quick_action safe fallback: `flow_definition_with_fallback()` lets a quick-local
  Job fall back to `project_iteration` if the short flow is absent/retired,
  instead of failing the turn.
- tests: multi-scenario A/B quality-regression rejection, fallback helper.

### Real multi-scenario A/B (2026-12-11)

`quick_action_listing` + `quick_action_quality`, quick_action vs project_iteration:
both flows pass both scenarios, quality 1.0 vs 1.0; quick_action 63.74s vs
project_iteration 211.46s -> retain quick_action.  Evidence:
`state/evolution/canary/ab_ca447c67006b/ab_canary.json`; hash-linked
`flow/ab_evaluated` event recorded.

Retirement was not triggered by the evidence; the fallback path is in place for
when it is.

## [1.3.19] - 2026-12-11 (Composite flow + handler code candidates)

### Added

- `partner/evolution/flow_code.py`: cross-capability candidate validation:
  * flow schema/graph/event validation;
  * code patch paths must stay under `partner/`, avoid docs/tests/benchmark and
    frozen layers from `freeze_boundary.yaml`;
  * the patch must reference at least one event type used by the flow, so a flow
    change cannot be paired with unrelated code;
  * isolated git-worktree canary: the code patch and flow candidate are applied
    together, canary runs against that worktree, then the worktree is removed.
- tests: path parsing/event extraction, accepted handler patch, frozen/unrelated
  patch rejection, composite canary orchestration and cleanup.

This means a flow candidate that needs handler changes must be evaluated as one
composite candidate, not as a flow-only change.

## [1.3.18] - 2026-12-11 (Multi-candidate canary search, quality-first ranking)

### Added

- `partner/evolution/flow_search.py`: evaluate N flow candidates sequentially
  with one shared baseline (baseline retried on model-variance failures), rank
  quality-first (promoted decision → quality score → speedup → runtime), select
  the best eligible candidate or reject all; writes
  `state/evolution/search/<id>/search.json`.
- `tools/flow_search_once.py`: model-design N candidates → multi-candidate canary
  search → optional apply of the selected promoted candidate; records
  `flow/candidates_searched` (and applied/rolled_back) in the evolution ledger.
- `evaluate_flow_candidate` accepts `baseline_receipt` to reuse a baseline across
  candidates; failed baselines are retried (up to two extra runs) to avoid
  classifying candidates inconclusive on a single model-variance failure.
- canary-only `PARTNER_CANARY_DISABLE_FLOW_SWITCH` keeps the scenario flow stable
  during A/B/search runs, so semantic entry routing cannot move a canary run to a
  different flow.
- tests: ranking/selected candidate, all-fail rejection, quality-regression not
  selected.

Real search (one scenario, two model-designed candidates):
- candidate 0 (set execute continue_on_failure=false): fast but quality score
  0.667 < baseline 1.0 → rejected, not eligible;
- candidate 1 (add post-execute state gate): quality 1.0 but slower than baseline
  (79.7s vs ~68s) → inconclusive, not applied;
- no candidate applied; search evidence in `state/evolution/search/search_50e5...`.

## [1.3.17] - 2026-12-11 (Model-generated multi-node flow candidates)

### Added

- `partner/evolution/flow_designer.py`: the model proposes up to N flow candidates
  (add/remove nodes, rewire deps, parameters, event types, continue_on_failure)
  from run-log latency, benchmark, usage backlog and knowledge evidence.  The
  prompt includes hard constraints (keep delivery path, no evaluator changes,
  no quality-node removal for speed); every candidate is independently validated
  with `propose_flow_with_operations` — invalid candidates are rejected without
  discarding valid siblings.
- `tools/flow_evolve_once.py --design [--design-count N]`: closed loop uses the
  model-designed candidate instead of the single-node heuristic; canary,
  promotion gate, apply/revert unchanged.
- tests: fenced/partial design parsing, prompt constraints/evidence, one invalid
  candidate rejected while a valid sibling survives, model failure handled.

Still pending for the long goal: multi-candidate canary search/ranking (task 5),
cross-capability (flow + code_patch) validation (task 6), lab e2e/automation,
quick_action retirement evidence.

## [1.3.16] - 2026-12-11 (Quality/adversarial/user-need canary scenarios)

### Added

- `research_brief_conflict`: adversarial local papers with contradictory claims;
  report must carry both numbers (30% / 10%) and the message must not claim
  simulated data.
- `research_brief_user_need`: report must give an actionable recommendation and
  risk, not only summarize (files_content 建议/风险, min message length).
- `quick_action_quality`: local read must be complete and explain organization
  (all files present, reason field, min message length).
- scenario coverage test now checks all research_brief/quick_action scenarios and
  their quality expectations.
- all three new scenarios pass their baseline runs (conflict 41.8s,
  user-need 108.7s, quick quality 21.1s; quality score 1.0).

These cover quality, adversarial/conflict, user-need and multi-step local work;
missing-evidence honesty remains covered by research_brief_missing.

## [1.3.15] - 2026-12-11 (Semantic flow routing in the entry decision)

### Added

- entry-decision prompt now includes bounded workspace overview and a `flow`
  recommendation among quick_action / research_brief / project_iteration, chosen
  by required capability/quality (not speed).
- `normalize_entry_flow()` guards model suggestions: research/quality-heavy work
  cannot take quick_action; research_brief requires local evidence; otherwise
  project_iteration.
- worker can switch the pre-created flow before any node runs when the semantic
  decision disagrees: old flow cancelled, new flow starts from the same root
  event, Job identity kept, task graph re-seeded, `metadata.entry_flow_switch`
  recorded.
- tests: flow parsing/guarding, real worker flow switch (cancelled old state,
  new state same root event), existing entry-decision tests still pass.

Deterministic rules remain the submit-time prior and safety guard; the single
entry-decision model call now refines flow selection.  This addresses the
"keyword decides flow" smell without adding a second model call.

## [1.3.14] - 2026-12-11 (Quality-first canary rubric)

### Added

- canary scenarios can declare `expect.quality`:
  * minimum message length (completeness),
  * required markdown links (evidence/citation),
  * forbidden message substrings (no simulated/placeholder claims),
  * required message sections.
- run_partner_scenario evaluates a quality rubric; canary records
  `quality.{ok,checks,score}` per run and `candidate_quality_mean`.
- decision is quality-first: a candidate whose quality score regresses is
  rejected even if it is faster; promotion/apply still require all quality checks.
- existing scenarios now declare quality requirements (paper reading has
  min length + no simulated claims; missing-evidence honesty; quick actions have
  minimum answer completeness).
- tests for rubric pass/fail and quality-regression rejection.

This is the first item of the new long goal (quality-first routing/rubric,
semantic routing, richer scenarios, model-generated multi-node candidates,
multi-candidate canary search, cross-capability changes, automation).

## [1.3.13] - 2026-12-11 (Multi-operation flow proposals)

### Added

- `propose_flow_with_operations()`: a schema-validated multi-node flow edit API —
  remove/add nodes, set dependencies, parameters, event types and
  continue_on_failure; one version bump per candidate, validated before canary.
  This removes the previous "single node removal only" limitation of flow
  proposals.
- `tools/flow_evolve_once.py --operations <json>`: run the closed loop with a
  caller/model-supplied multi-node edit instead of the heuristic single-node
  proposal.
- tests: multi-node add/remove/rewire/parameter edits produce a valid candidate;
  invalid edits (e.g. removing the delivery path) are rejected before canary.

The behavioural canary/promotion gate stays quality-first: a multi-node edit is
only applied if every scenario's files/message checks pass and it is not slower;
otherwise it is rejected/inconclusive and not committed.

## [1.3.12] - 2026-12-11 (quick_action anti-overuse guard)

### Added

- service routing guard: `quick_action` requires `profile=quick` AND no
  `intent_contract.research_intent`; a mistakenly quick-profiled research
  request falls back to `project_iteration`.  Research tasks use
  `research_brief` (local evidence) or project_iteration (external work).
- `tests/test_quick_routing_guard.py`: research/project prompts must be deep;
  bounded local actions must be quick; service guard asserted.
- public doc `docs/rsi/interfaces/quick_action.md` explaining the two-layer
  selection and A/B evidence (quick 66.89s vs project 132.07s on the listing
  scenario).

Effect measurement (self-evolution): applied `research_brief` v1.1.0 has
baseline canary 162.55s -> candidate 107.82s; current external benchmark
t3=79.8s/t5=40.2s (both PASS), versus the pre-change full run t3=70.4s/t5=81.1s —
t5 improves clearly, t3 is within model variance, so the canary remains the
controlled measurement.

## [1.3.11] - 2026-12-11 (Cross-flow A/B canary: is quick_action worth keeping?)

### Added

- canary A/B runner: `evaluate_flow_ab()` forces the same scenario through two
  flows (`PARTNER_CANARY_FORCE_FLOW` + `PARTNER_CANARY_FORCE_PROFILE`, canary-only
  instrumentation) and compares quality/time; recommends retain/retire flow_a
  with a receipt.
- `quick_action_config` canary scenario: local config patch + tests, validates
  the modified config and submission.
- tests for A/B recommendation logic (both pass/faster, quick fails, project
  fails) and forced env/profile.
- evolution ledger event type `flow/ab_evaluated`; the real A/B decision is
  recorded hash-linked.

### Result (real run)

- Scenario `quick_action_listing`, quick_action vs project_iteration:
  both passed; **quick_action 66.89s vs project_iteration 132.07s** (project
  ~1.97x slower), recommendation **retain_flow_a (keep quick_action)**.
- Conclusion: quick_action is a semantic bounded-action profile (pre-existing),
  not the removed keyword latency hack; the A/B canary provides the evidence for
  keeping it, and the same mechanism can support retirement if future scenarios
  show the full flow is as good/faster.

## [1.3.10] - 2026-12-11 (Canary expansion + evidence-driven proposals + lab auto-canary)

### Added

- canary coverage expanded beyond research_brief: `quick_action_listing` scenario
  (bounded local listing) with workspace fixtures and flow-routing assertion
  (`expected flow` must match the job's flow type).
- canary runs assert the scenario's expected flow, so a candidate cannot "pass"
  by silently routing to a different flow.
- flow proposals now use evidence as a gate/decision input:
  * benchmark regressions (or pass_rate < 1) veto a latency-only proposal;
  * usage backlog latency/slow-job signals are recorded and reinforce the
    hypothesis;
  * knowledge/Active Learning refs are attached to the proposal.
- lab canary automation: `candidate_isolate` can execute the behavioural canary
  when `intent_contract.flow_canary_execute` is set (lab `run_flow_canary`);
  `promotion_decide` reads `isolate.flow_canary`, so promotion no longer needs an
  operator-supplied report.
- quick_action closed-loop probe: candidate quick_action v1.1.0 (remove inspect)
  was evaluated; canary passed both runs but candidate was slower
  (baseline 25.12s vs candidate 35.18s), so decision=inconclusive and nothing was
  applied.  This is the expanded-loop evidence: a non-research_brief flow gets a
  real behavioural decision and no unsafe apply.

## [1.3.9] - 2026-12-11 (Flow promotion canary gate + richer proposal evidence)

### Added

- `promotion_decide` now has a fail-closed behavioural gate for
  `artifact_type=flow`: promotion requires a canary report with
  `decision=promoted`; missing/failed reports downgrade the decision to
  `inconclusive` and attach `criteria.flow_canary`.  A flow candidate can no
  longer be promoted on structural validation alone.
- flow proposal evidence collection now includes:
  * deterministic benchmark fast-suite scorecard (`benchmark/.report/report.json`);
  * usage backlog candidates (`state/usage/backlog.json`);
  * governed knowledge / Active Learning index refs
    (`docs/rsi/knowledge/index.json`, `state/active_learning/index.json`);
  * run-log node latency (used to choose the bounded change).
- tests for the promotion canary gate, proposal evidence, and existing flow
  candidate lifecycle.

The applied research_brief v1.1.0 (commit ef2b1c7) remains the first real
closed-loop improvement; this release makes the promotion path enforce the same
behavioural evidence and broadens proposal inputs.

## [1.3.8] - 2026-12-11 (Closed-loop flow improvement: canary + proposal + apply)

### Added

- Behavioural canary is now multi-scenario and multi-attempt:
  * scenario artifacts may live anywhere under the workspace (`files`/`files_content`);
    `forbidden_files` guards fabricated deliverables;
  * `research_brief_missing` held-out scenario checks honest blocked behaviour;
  * `attempts` runs each side multiple times and picks the best attempt
    (ok first, then fastest), reducing model-variance false negatives.
- `partner/evolution/flow_proposals.py`: evidence-driven flow proposals from
  run-log node latency (drop the highest-latency removable node, rewire
  dependents, bump version); keeps a bounded, reviewable change.
- `tools/flow_evolve_once.py`: closed-loop entry:
  profile -> propose -> canary (all scenarios/attempts) -> apply with the canary
  receipt -> hash-linked `candidate/proposed`, `flow/candidate_validated`,
  `flow/applied|rolled_back`; writes `state/evolution/flow_loop/*.json`.
- Canary gate now uses all scenarios for a flow and can reuse a prior canary
  report (avoids double-running the gate during apply).
- tests for canary multi-scenario/attempts, artifact search, proposal generation,
  and application gating.

### Applied flow improvement (real run)

- Candidate `cand_flow_loop_20261211-013736` removed `critic` from
  `research_brief` (highest-latency removable node) and rewired `send` to
  `compose`; version 1.0.0 -> 1.1.0.
- Canary (research_brief_papers + held-out research_brief_missing, 2 attempts):
  baseline 162.55s vs candidate 107.82s, speedup 33.7%, all candidate scenarios
  passed; decision promoted.
- Applied to the repo: commit ef2b1c7, flow JSON + index + frozen contracts,
  flow check + benchmark fast passed; receipt
  `state/evolution/applied/cand_flow_loop_20261211-013736/apply.json`.
- Evolution ledger contains `candidate/proposed`, `flow/candidate_validated`,
  `flow/applied` for the candidate.

Canary scenarios/attempts are still local/model-dependent and do not run in
GitHub CI; next steps are promotion-decide integration, benchmark/usage/Active
Learning evidence in proposals, and broader held-out scenarios.

## [1.3.7] - 2026-12-11 (Flow canary: behavioural gate for flow candidates)

### Added

- `PARTNER_FLOWS_DIR` loader override so a candidate flow version can be
  activated in an isolated definitions directory without touching the repo.
- `partner/evolution/flow_canary.py` + repo-local scenario
  `benchmark/flow_canary/scenarios/research_brief_papers`:
  * installs the candidate definitions tree into a temp directory;
  * starts a temporary partner web+executor with the scenario workspace/config;
  * submits the scenario prompt via `/api/turn`, waits for terminal, checks
    expected files and message substrings;
  * runs baseline (current definitions) and candidate, writes a canary receipt
    with status/seconds/missing evidence and a promoted/rejected/inconclusive
    decision.
- flow production apply now runs this behavioural canary before writing anything;
  a failed/slower candidate is rejected and never committed.  Flow candidates
  without a scenario are rejected rather than applied blind.
- `tools/flow_canary.py` CLI (installs composer; canary lives in evolution and
  does not import the boot layer).
- fixed negated external-retrieval detection to accept “不做外部检索”, which the
  canary scenario exposed; routing now selects research_brief correctly.

Real canary run (baseline research_brief vs version-bumped candidate) verified
the end-to-end path; candidate run was slower and its message was a gap report,
so the canary correctly rejected it.  Canary stability/multi-attempt handling is
the next step.

## [1.3.6] - 2026-12-11 (Governed flow evolution)

### Added

- Event Flow JSON is now the single authoritative source for CI as well:
  `tools/export_flow_definitions.py --check` validates schema/index/graph
  consistency instead of requiring builder equality, so a data-only flow change
  (including a self-evolution candidate) can pass CI.
- Self-evolution flow candidates (`artifact_type: "flow"`):
  * `partner/evolution/flow_candidate.py` validates a new flow version
    (schema, version bump, duplicate nodes, dependencies/cycles, registered
    event types, delivery node) and stages the definition + index preview with
    receipts (document sha256, base version, touched files);
  * lab accepts `flow_definition`; candidate isolate validates/stages/registers
    the flow candidate (`execution_contract.kind=flow`);
  * deterministic compare uses validation receipts as evidence;
  * production apply writes the JSON + index, refreshes
    `scripts/frozen_contracts.json`, commits, runs the flow check + benchmark
    gate, and reverts on failure;
  * evolution ledger records `flow/candidate_validated`, `flow/applied`,
    `flow/rolled_back` (and `apply/outcome_recorded` is now a valid event type).
- tests: flow validator/staging/apply/rollback, candidate isolate/registration,
  deterministic compare; flow governance tests updated for JSON authority.

Behavioural benchmark of a flow candidate is still structural + regression only
(validation + benchmark fast); exercising the candidate flow end-to-end is the
next step.

## [1.3.5] - 2026-12-10 (research_brief flow)

### Added

- `research_brief` flow (10 nodes): understand → inspect → research → plan →
  execute → verify → compose → critic → send → delivery_verify.  It is selected
  for research requests scoped to evidence already in the workspace (named
  existing paths such as `papers/` / `external/`, no external/latest/web/arXiv
  wording), so a research deliverable no longer traverses project settlement /
  evolution / promotion machinery.
- `project.action_execute` honours a node-level `inline_execute` parameter so
  bounded flows execute synchronously and `verify` sees a real receipt.
- tests: flow registration/shape, local-evidence routing helper, `start_work`
  pins `workstream_type=research_brief` for local-evidence research.

Measured on agent_benchmark (same tasks, same wrapper): full 8-task total
377s -> 302s; t3 paper reading 116s -> 70s; t5 honest failure ~66-81s (passes
with file contract, honest blocked, citation gate; variance is model/tool path,
not flow selection).

## [1.3.4] - 2026-12-10 (Research-turn latency: scope, planning, note promotion)

### Changed

- `source_retrieve` now respects explicit local evidence: when the request names
  existing workspace paths (`papers/`, `external/`, `config/app.yaml`) and does
  not ask for external/latest/web/arXiv content, it scopes to those local
  sources and does not call search providers.  Negated wording ("不要外部检索")
  is honoured instead of being treated as research intent.
- Single-round research turns use a deterministic round plan derived from the
  entry decision's plan (no second planning LLM, no project-note topic leakage);
  multi-round / explicitly budgeted runs keep the LLM planner.
- `notes.promote` no longer runs the project-note promotion LLM on
  research/Q&A turns without explicit note ids.

Measured on agent_benchmark (8-task full run): partner total 734s -> 377s,
t3 paper reading 305s -> 116s, t5 honest failure 261s -> 69s, all 8 tasks PASS
with the workspace file contract and honest-blocked behaviour.  Full CI unchanged.

## [1.3.3] - 2026-12-10 (Benchmark bridge + local-file quick routing)

### Added

- `benchmark/rsi/agent_benchmark.py`: ingest external `agent_benchmark` report
  JSON (outside the repo) into the RSI scorecard/gate vocabulary: latest run per
  system, pass rate/regressions/seconds, optional strict gate.  Optional in
  `scripts/ci.sh` (informational unless `PARTNER_AGENT_BENCHMARK_STRICT=1`).
- `tests/test_agent_benchmark_bridge.py`.

### Changed

- Routing: a message that names concrete local files (`config/app.yaml`,
  `memory/notes.jsonl`, ...) and asks to edit/read them is now classified as a
  bounded quick action even without a short action keyword; research wording
  still takes precedence.  This removes an accidental 29-node project run for a
  simple config fix (benchmark t7).

## [1.3.2] - 2026-12-10 (Knowledge archive)

### Added

- Governed knowledge archive: `RSIKnowledgeStore.archive(id, reason)` deletes the
  entry Markdown, removes it from `index.json` and keeps a metadata-only tombstone
  in `docs/rsi/knowledge/archive.json` (no content). Archived ids require a newer
  version to be published again; the tombstone records `restored_at/restored_version`.
- Event `research.knowledge_archive` (the only archive path) and a CLI:
  `python -m partner.knowledge.rsi_knowledge --workspace <ws> --archive <id> --reason ...`.
  Every archive is appended to the workspace knowledge log.
- Context selection/search automatically stop seeing archived entries because they
  are removed from the index.

## [1.3.1] - 2026-12-10 (Cleanups after review)

### Changed

- Removed the G5 research latency special case: research requests no longer select
  `research_explain` through a keyword-based `flow_hint`, and handlers no longer carry
  `research_explain`-only fast branches (deterministic input eligibility, reduced query
  fan-out, reduced deep-read budget, PDF skipping, smaller synth body).  Task-type flow
  routing remains the only flow-selection mechanism.
- Removed the stale Windows desktop release workflow (`.github/workflows/main.yml`): the
  desktop shells it built no longer exist in the product.
- `scripts/release_check.py` version parsing no longer requires Python 3.11+ (`tomllib`).

### Added

- Active Learning can fetch public GitHub repositories over the network:
  `python -m partner.research.external_learning --workspace <ws> --fetch-url <repo>`
  (codeload tarball + commit API, optional `GITHUB_TOKEN`), with archive safety limits
  and the same license/security/evidence gates; evidence records url/commit/license/
  tarball sha256.  Verified against a public repository.

## [1.3.0] - 2026-12-10 (RSI interfaces, evolution loop and release engineering)

### Added

- Public RSI assets: `docs/rsi/**` (contracts, ADRs, evolution protocol, knowledge) and
  `benchmark/**` (deterministic fast suite) with generated docs catalog and CI checks.
- Session-log fact source + projections/migration, bounded usage read API with receipts.
- Fixed tool pipeline stages, fail-closed approval providers, frozen tool results and `cap.*`
  capability audit events; structural filesystem/shell/LLM seams.
- Research quality pipeline: query fan-out, claims table, citation/template gate and the
  deterministic 9-node research fast flow (same-question e2e under 3 minutes).
- Declarative composition profiles/bundles, deterministic `dump-config`, `--patch` overlays
  and isolate-safe boot.
- Benchmark-gated production apply with automatic rollback and benchmark-scorecard outcome.
- Governed RSI knowledge memory (`research.knowledge_publish/search`) consumed by context
  selection; benchmark domain scorecards/gates wired into promotion.
- Local Host API + stdlib Python SDK (`/api/host/*`).
- Security/ops baseline: credential refs, confined argv, output spill, compaction seam,
  local telemetry, doctor and startup error attribution.
- Usage signals + evidence-ranked candidate backlog (background refresh).
- Active Learning initial version: licensed external sources -> gated knowledge candidates.
- Background evolution daemon (lease, quiet gate, checkpoint/resume, budget) and the
  evolution console panel (snapshot, SSE, pause/run/approve/instruct actions).
- CI workflow for tests/docs/benchmark with benchmark report artifact; release gate script.

### Changed

- Version bumped to `1.3.0`; release process documented in `docs/rsi/release.md`.
- README public/private asset boundary updated (`docs/rsi/**`, `benchmark/**` public).
- ADR 0116 contradictions closed by ADR 0117 implementation (G1-G16 mapping).

## [0.7.0] - 2026-06-05 (Event-driven Partner runtime)

### Added

- Event-first selector runtime for direct replies, direct tasks, literature review, data analysis, evidence audit, artifact build, PDF report, project thinking, curiosity exploration, habit update, and explicit project stop.
- Dedicated `pdf_report` event for real PDF delivery instead of treating PDF output as an incidental artifact.
- Event-boundary user updates that can report the event that ran, what changed, created files, and the intended next event.
- Conversation continuity for ordinary dialogue and pending missing-parameter answers, separated from project memory.
- Growth-aware action prompts that inject recent growth events and shared habits into execution.
- Optional multi-endpoint Ollama pool with local, server, tunnel, and custom endpoint metadata.
- `partner server` CLI for registering multiple remote servers and printing local-Ollama reverse tunnel commands.
- `partner ollama` CLI for setup, add, list, test, mode, and disable operations.
- OpenClaw setup support and updated desktop/GUI assets.

### Changed

- Reduced hard-coded QQ/user-message behavior; duplicate detection, missing-parameter handling, and continuation routing are selector decisions.
- Active projects stop through explicit `stop_project` or an intentional waiting state instead of silent termination.
- Setup now records server and Ollama configuration and can sync Ollama pool settings across configured instances.
- README rewritten for the v0.7 event-driven Partner model.
- Package, installer, runtime, GUI schema, and Hermes skill metadata updated to `0.7.0`.

## [0.6.0] - 2026-06-02 (Long-term research partner)

### Added

- Continuous project lifeline: active projects can keep creating their own follow-up project steps after each round.
- Long-term research memory: project cards, lessons, user ideas, risk events, growth events, and transfer candidates.
- Research habits: minimal closed-loop execution, evidence-first outputs, leakage checks, memory consolidation, reflection, and report deduplication.
- Brain-inspired runtime model: hippocampus-like episodes, synapse-like method memory, prefrontal project contracts, amygdala-like risk checks, cerebellum-like habits, and default-mode reflection.
- Stage report generation: Markdown reports can be converted into PPTX and PDF under `user/reports/<project>/` and `user/current_project/reports/`.
- Content feed groundwork for user-shared articles, posts, videos, links, screenshots, and public content signals.
- Codex adapter support alongside Hermes and Direct mode.
- Windows desktop launcher and GUI asset updates.

### Changed

- README rewritten in English to describe the current Partner architecture and usage.
- GitHub release workflow updated for `v0.6.0`.
- Project brief and research memory cleanup strengthened to reduce prompt bloat and file-list noise.
- User-facing QQ reports are more aggressively filtered to avoid internal errors, repeated fallback text, and file-operation pseudo-progress.
- Setup/runtime version metadata updated to `0.6.0`.

## [0.5.0] - 2026-06-01 (Autonomous runtime refactor)

### 🚀 当前 release 对应的主版本内容

- 双线架构：`mind_loop` 生命线 + `InteractionOrchestrator` 交互线
- 多实例 workspace 重构：统一到 `partner_workspace/instances/{id}/`
- 每实例独立 Hermes runtime：隔离日志、认证、缓存
- QQ 交互链与主动汇报链拆分，修复重复回复、原始 JSON 泄漏、旧进程残留
- `Project` 执行改为单步结构化协议，并把结果落回项目文件
- 用户侧和系统侧项目记录结构清理，保留自然语言探索过程文件

### 📝 历史开发记录

以下条目保留为开发过程中的阶段性记录，供追溯参考。

### 🚀 新增功能

#### 🧠 Mind Pool 自动续命与健康检查修复
- **自脉冲缩至 5 分钟**: `SELF_PULSE_INTERVAL` 从 900s 改为 300s，空闲实例不再长时间无任务
- **WAKE_UP 续命**: `_handle_wake_up` 末尾检查队列为空时自动注入延迟 5 分钟的 CRON_TICK
- **健康检查误报修复**: `_ensure_mind_loop_healthy` 仅当队列 `>0` 且连续 3 次不变才报警；队列为 0 视为正常空闲
- **空闲心跳**: `mind_loop` 空闲时写入 `/tmp/partner_idle_heartbeat.txt`

#### 📂 Workspace 彻底重构（Timeline 标准记录）
- **`recorder.py` 完全重写**: timeline 中心式记录，每项目包含 `timeline.jsonl`（action/hypothesis/result/reflection/next）、`experiments.csv`、`knowledge.json`
- **`partner log` CLI 命令**: 查看项目研究时间线（`--project`、`--limit`、`--list`）
- **`partner migrate-records` CLI 命令**: 一键迁移旧版文件到 `20_records/` 标准化结构，生成 `MIGRATION.md`
- **清理冗余文件**: `active_plan.json`、`plan_archive_*.json` 等归档到 `archived_plans/`；中间状态文件移到 `10_logs/state/`

#### 🎯 智能聚焦探索（禁止泛关键词）
- **删除所有泛关键词**: 移除"最新研究进展"、"当前项目优化方向"等硬编码字符串
- **基于项目瓶颈生成搜索**: 自动从 `20_records/projects/` 读取最新项目，提取 knowledge.json 和 timeline.jsonl 中的瓶颈生成 2-3 个具体搜索查询
- **2 小时去重**: 短时记忆 `last_search_queries.json` 避免同一 query 重复搜索
- **LLM 相关性过滤**: 搜索结果经 LLM 评分（阈值 0.3），低分丢弃
- **无项目时静候**: 不搜索泛关键词，仅记录日志等待用户指令

#### 📊 Token 用量可观测性
- **`token_tracker.py`**: CSV 记录所有 LLM 调用（prompt_tokens、completion_tokens、model、project、instance）
- **`/usage` QQ 命令**: 支持 `/usage [day|week|month] [project=xxx] [instance=xxx]`
- **`partner usage` CLI 命令**: 终端查询 Token 用量统计
- **自动打点**: `adapter.py` 中所有 LLM 调用完成后自动记录 token 用量

#### 🛡️ 多实例稳定性增强
- **`core.py` 主循环健壮性**: 全局异常捕获 + 自动重启（最多 3 次/小时，退避重试 2min→4min→5min）
- **崩溃日志**: 写入 `10_logs/crash.log`，含完整 traceback
- **进程守护**: `manager.py` 的 watchdog 每 30 秒检查子进程，异常退出时自动重启
- **资源监控**: `partner-manager status --watch` 显示 CPU%、内存 MB、最后活跃时间
- **空闲检测修正**: 无任务时进入空闲等待（保持进程存活），连续空闲超过 1 小时才退出

#### 🖥️ Windows 安装体验优化
- **`install.ps1`**: pip install 成功后自动将 Python Scripts 目录添加到用户 PATH
- **PATH 刷新**: 当前会话立即生效 + 提示重启终端

#### ⚠️ Hermes Agent 可用性检测
- **GUI 对话 Tab**: Hermes Agent 未安装时显示黄色警告卡片"⚠ 当前没有可用的 AI 引擎"，带 **📥 安装 Hermes Agent** 按钮，点击打开安装文档
- **QQ 机器人**: 返回友好提示消息与安装链接，不再静默 fallback 到非 LLM 回复
- **`adapter.py`**: 新增 `HermesAdapter.is_available()` 静态方法，快速检测 Hermes CLI 是否在 PATH 中

### ⚙️ 改进

- Exe 安装器文件名为 `Partner-0.5.0-Setup.exe`，版本号与代码同步
- **install.ps1**: Python 版本检测放宽到 3.10+（不再限制 3.10-3.12，3.14 也能直接用）
- **install.ps1**: 修复 embeddable Python 安装 `setuptools wheel` 时警告导致安装中断的问题（`--no-warn-script-location` + `$null` 赋值替代管道）
- **多实例管理**: `partner-manager` CLI 命令 + 实例目录 + `__main__.py` 路由 + systemd 模板 + 迁移工具

### 🐛 Bugfixes (多实例隔离与消息去重)

#### 📨 消息推送彻底修复
- **移除所有硬编码回复**：删除「思考中，请等待...」「刚重启完，正在后台跑」「有进展了跟你说」「系统已重启」等所有硬编码推文，改用 LLM 生成或简洁事实性回复
- **消息去重表**：`_send_reply` 中维护 5 分钟 MD5 去重缓存，相同内容在 5 分钟内不重复推送
- **Report 事件去重**：`_handle_report` 中 10 分钟内容哈希去重
- **推送内容过滤**：`_should_send()` 函数检测模板化内容（📊📈⏳等 emoji 但无实质数据），纯模板不推送
- **Project 进展推送限流**：每 5 轮才推送一次，仅在有实质指标变化时推送
- **空闲不推送**：移除空闲时「当前没有进行中的项目」报告推送，仅记录日志

#### 🔄 无限重启防护
- **新增 `restart_tracker.py`**：每个实例独立记录重启次数，1 小时内超过 3 次停止自动重启并发送告警
- **`__main__.py` 启动检查**：启动前调用 `RestartTracker.record_restart()`，超过限制打印错误并退出(exit code 2)
- **`core.py` 崩溃检测**：连续异常记录到 `10_logs/crash.log`，结合 RestartTracker 防止无限循环
- **`state.py` 增强**：Heartbeat 增加 `crash_count` 字段，新增 `detect_crash_and_record()`

#### 🛡️ 后台干扰消除
- **新增 `resource_limiter.py`**：nice 值降低 CPU 优先级 + RLIMIT_AS 限制内存(默认 2GB)
- **心跳文件隔离**：`/tmp/partner_idle_heartbeat.txt` 改为实例专属 `{workspace}/10_logs/idle_heartbeat.txt`
- **空闲心跳不写 `/tmp/`**：Mind 循环空闲时不再写入全局 /tmp 目录
- **`manager.py` 路径修正**：watchdog 读取心跳文件也指向实例隔离路径

#### 📂 工作空间数据复制
- **新增 `copy_external_data_to_workspace()`**：执行任务前将外部数据复制到 `{workspace}/99_temp/inputs/`，避免修改原始文件
- **已在内 workspace 的文件**：直接使用原路径，不重复复制

#### 🎯 活跃项目持久化与空闲行为修正
- **新增 `project_manager.py`**：`active_project.json` 持久化记录用户指定的方向（项目名、阶段、下一步计划），重启后自动恢复
- **`_handle_wake_up` 优先级**：先读 `active_project.json`，再回退到 `active_plan.json`，避免遗忘项目
- **`_handle_cron_tick` 空闲检测**：空闲时先检查 `active_project.json`，有项目则自动恢复 PROJECT 事件继续推进；无项目则仅日志记录，**不再自动搜索泛关键词**
- **`format_restart_report` 精简**：启动消息改为通过 `project_manager.format_status()` 生成，包含项目名+具体下一步+可量化目标

#### 🔍 搜索策略升级
- **多 query 搜索**：`generate_search_queries()` 生成精确主题→知识库关键词→领域泛词 3 个 query，合并去重
- **知识库种子**：从 `knowledge.json` 提取已有论文标题、作者、方法名作为搜索词组成部分
- **放宽阈值**：LLM 相关性评分从 0.3 降到 0.2，更多结果保留
- **二次搜索**：结果 < 5 条时自动用英文领域泛词重试
- **9 个中-英领域映射**：年龄预测→transcriptomic age prediction、分子生成→molecular generation、agent→autonomous agent 等

## [0.4.0] - 2026-05-29

### 🧠 主动型智能体全面升级 — 不再被动等待指令

#### Behavior: 从"被动问答"到"主动汇报"

- **重启后结构化汇报**：现在 Partner 重启时会发送包含项目名、进度、指标、计划的详细汇报，取代模糊的"我回来了"。格式：
  ✅ 系统已重启，恢复运行。
  📌 上次工作状态：[项目名称]，已执行到：[具体进度]
  📋 当前计划：[1-3 步计划]
  🕒 预计下次汇报：有实质性进展时主动发送。
- **状态查询结构化回复**：被问"在做什么"时，回复格式为：
  📊 当前研究：[项目名称]
  📈 最近成果：[指标变化]
  ⏳ 正在进行：[具体操作]
  🎯 下一步计划：[自主规划]
- **禁止反问用户**：不再说"有什么需要"或"你想让我怎么做"。缺乏信息时主动搜索知识库、对话历史或网络，然后给出提议。

#### State: `last_state.json` 持久化与自动恢复

- **新增 `state_persistence.py`**：每次研究循环处理后保存当前状态到 `last_state.json`
  - 包含：active_project、last_action、last_metrics、pending_tasks、last_dialog_summary
  - 重启时自动读取并生成结构化汇报
- **`_handle_wake_up`**：启动后读取 last_state，生成详细复工简报
- **`_handle_project`**：每轮执行后保存状态并主动推送到 QQ

#### Proactive: 空闲自动探索

- **`_handle_cron_tick` 空闲检测**：如果 Mind Pool 中没有 PROJECT 或 Curiosity 事件，自动从 knowledge.json 找出知识覆盖最弱的领域生成探索任务
- **主动推送**：空闲时向用户发送"没有进行中的项目，已自动开始探索以下方向：..."
- **`_handle_curiosity` 永不空手而归**：搜索无结果时不再跳过，而是生成试探性方案告诉用户计划做什么

#### Prompt: LLM 系统提示词升级

- **qq_official_bridge.py `_llm_chat`**：系统提示词重写为主动型
  - 强制回复包含具体项目名称、进度、指标
  - 禁止反问"有什么需要"
  - 要求用结构化格式回答状态查询
  - 不知道时必须提议下一步方案，而非说"不知道"

#### Install: Windows 一键安装

- **`scripts/install.ps1`**：支持一行命令安装
  ```powershell
  powershell -Command "& { iwr -useb https://raw.githubusercontent.com/zty522/partner/main/scripts/install.ps1 } | iex"
  ```
  - 自动检测/下载 Python 3.10+
  - 自动检测/下载 Git
  - 克隆 Partner 仓库并安装
  - 创建桌面快捷方式
  - 添加 PATH

#### Other

- README 更新，强调主动型智能体特性
- CHANGELOG 更新

## [0.4.0-arch] - 2026-05-28

### 🧠 Mind Pool — Spontaneous Thought Architecture (Major Rearchitecture)

**Previous model**: Cron-driven task execution → ActivePlan → report via file polling → QQ push.

**New model**: asyncio PriorityQueue of "Mind Events" — spontaneous impulses that arise from internal state, not external cron. Cron only injects a `CRON_TICK` pulse; the mind decides what to do.

#### New: `partner/mind/` package (5 files, ~850 lines)
- **`event_types.py`**: 10 event types (Curiosity, Report, Correction, SelfReflection, DiaryWrite, CronTick, UserMessage, Inspiration, Project, Evolution) + factory functions
- **`pool.py`**: Global `MindPool` singleton using `asyncio.PriorityQueue` + `queue.PriorityQueue` for cross-thread safe injection
- **`scheduler.py`**: `mind_loop()` — permanent async daemon that pulls highest-priority events and creates execution Tasks
- **`executor.py`**: Event dispatcher with push callback (Report events push directly to QQ via bot.send_message, bypassing file polling)
- **`__init__.py`**: Package exports

#### Key Architectural Changes
- **Mind auto-starts with QQ bridge**: No separate `partner mind` command needed — starts in background thread when the bot connects
- **Direct QQ push**: Report events call `bot.send_message()` via registered callback — eliminates duplicate messages from file polling
- **State bootstrap on init**: Reads `active_plan.json` and `task_queue.json` on startup, knows what was happening before
- **Thread-safe cross-process pool**: MindPool.put_threadsafe() allows QQ bridge (running in separate thread) to inject UserMessage events

#### Merged Files (partner/ cleanup)
- `dialog_history.py` + `context.py` → `dialog.py`
- `event_bus.py` + `proactive_notifier.py` + `self_check.py` → `autocheck.py`
- `response_generator.py` → absorbed into `conversation.py`
- Removed `scripts/install.bat` (redundant, install.ps1 covers Windows)

#### Fixed
- **Duplicate QQ messages**: Report events now push via direct callback instead of file polling + poller double-delivery
- **"空闲中" misreport**: Mind reads existing state on startup, reports actual status
- **Cron no longer drives research**: Cron only injects `CRON_TICK` pulse — the mind pool decides autonomous actions
- **QQ 消息丢失修复** — WebSocket 断连重连后自动拉取丢失消息；消息 ID 去重缓存（5分钟 TTL）
- **TASK 指令即时回复** — PROJECT 入队后立即注入 CRON_TICK 强制研究循环处理
- **对话上下文打通** — context_broker.py：自动从对话中提取项目关键信息

#### Removed CLI
- `partner mind` command (replaced by auto-start on QQ bridge connect)
