---
id: adr_0125_freefall_cua_planner
title: "0125 — Freefall-style CUA planner as the default engine, with risk gate and bridge stop contract"
tier: L2
authority: canonical
updated_at: 2026-12-22
owner: partner
tags: [adr, architecture, cua, planner, streaming, freefall, risk-gate, engine-mode, bridge, approval, instant]
schema_ref: ""
max_chars: 30000
---

# 0125 — Freefall-style CUA planner as the default engine, with risk gate and bridge stop contract

> Status: decision (2026-12-22). The partner (server) side is implemented in this
> repository. The Windows bridge (`partner-win`) is not part of this repository;
> the required local bridge changes are listed below and are not claimed as done.

## Context

The CUA path used `AgentLoop`: the model called the `computer_use` tool one
round at a time, each call entering the shared `ToolPipeline` for approval,
hooks, session logging and audit. That path remains valuable and stays
selectable with `engine: "tool"`.

The December 2026 work adds a Freefall-style planner: the model streams short
line commands (`click 120 240`, `type "..."`, `done "..."`), each complete line
is executed immediately, and results/screenshots/feedback are fed into the next
round. The planner runs on the same server-side seams as `AgentLoop`, so the
existing approval and audit rules remain the boundary. At the same time the
repository landed a deterministic CUA risk gate (`partner/cua/safety.py`) and a
no-model instant-command API (`partner/cua/instant.py`).

## Decision

### 1. Engine selection and fallback

- `engine: "freefall"` is the new default for CUA turns; `engine: "tool"` keeps
  the original tool-calling `AgentLoop` unchanged.
- Resolution precedence: explicit call argument > `PARTNER_CUA_ENGINE` >
  `<workspace>/config/cua.json` `engine` > `freefall`. Invalid values fall
  through to the next source. The same pattern applies to
  `engine_mode`/`PARTNER_CUA_ENGINE_MODE`, `stream`/`PARTNER_CUA_STREAM` and
  `max_seconds`/`PARTNER_CUA_MAX_SECONDS`.
- `chat_runner.run_agent_turn` selects the planner only when CUA is actually
  enabled. Non-CUA turns and a disabled CUA configuration never enter the CUA
  planner. `run_cua_turn` keeps its previous signature plus these optional
  arguments.

### 2. Planner loop and streaming

- One round builds a prompt from: the task, the latest screenshot image(s), the
  command/result history, notes, tasks and recent feedback; it calls the model
  with the planner system prompt, the CUA tool contract and the mode rules.
- When `stream` is true and the provider exposes `stream_chat`, the planner
  consumes SSE deltas and feeds `LineParser` incrementally. Each complete line
  is executed before the stream is consumed further.
- If streaming fails **before any command of the round ran**, the round is
  retried once non-streaming. If a command already ran, the reply is never
  replayed through a second request; the failure is fed back.
- Providers without a stream API, or `stream: false`, use the existing
  `chat` call. Native `tool_calls` replies remain a compatibility path through
  the same pipeline.
- Every action line becomes a `computer_use` `ToolCall` through the caller's
  `ToolPipeline`: existing pre/post hooks, `PathGuard`/`ReadOnlyGuard`, CUA
  approval, session events, audit and screenshots-as-model-images still apply.
  The planner never calls the bridge directly.
- `max_steps` bounds planner rounds (default 64, clamped `[8, 400]`);
  `max_seconds` bounds wall clock (default 1800, clamped `[1, 86400]`).
  Exhaustion triggers one tool-free final-answer call; a non-empty answer is
  `done`, otherwise the honest status is `max_steps` / `time_budget`.
- Result statuses: `done`, `cancelled`, `time_budget`, `max_steps`, `error`.
  Cancel is checked before each round and between streamed chunks; a CUA
  action whose status becomes `cancelled` stops the turn. Cancelled actions are
  not retried.

### 3. Risk gate is on by default for the planner

- Before dispatch the planner calls
  `partner.cua.safety.classify_tool_action(app, action, params, task=...)`.
  A classifier exception is treated as a refusal (fail-closed).
- `deny` is short-circuited before the pipeline; the refusal is logged and fed
  back, and the action never reaches the bridge.
- `confirm` must be shown to a human even in `approval_mode: "auto"`. The
  planner's `RiskApproval` router sends such calls to a manual
  `CuaApprovalProvider` (`no_approval_expiry=True`), so the row stays pending
  until the user allows/denies it. `RiskApproval` also refuses `deny` and
  refuses `confirm` when no manual provider exists; a confirmation never falls
  back to the auto provider.
- Every other call uses the caller-selected provider: manual mode waits for
  the web approval dock; auto mode writes the action already approved
  (`decided_by=auto`). The caller's safety policy wrapper, when present, still
  wraps this router, so the existing safety pre-hooks and approval gate keep
  applying.
- The risk gate does not weaken manual-mode approvals: all actions still
  require approval in manual mode.

### 4. Modes

| mode | behavior |
|---|---|
| `drive` | Execute command lines immediately through the pipeline. |
| `dry_run` | Parse and record the planned call and a plan summary; never call the pipeline or bridge and never change the screenshot. |
| `guide` | Only `GUIDE_ALLOWED_COMMANDS` (`say`, `note`, `point`, `clear`, `done`) pass. Action commands are refused with feedback and never dispatched; a dedicated guide prompt says the model did not perform the action. |
| `background` | Reserved accessibility/background contract; rejected with `cua_background_unavailable` (HTTP 501) until the Windows bridge exists. |

### 5. Configuration

`<workspace>/config/cua.json` (or `PARTNER_CUA_CONFIG`) gains:

```json
{
  "engine": "freefall",
  "engine_mode": "drive",
  "stream": true,
  "max_seconds": 1800
}
```

`max_steps` already existed and now also bounds planner rounds. All resolver
functions fall back safely on invalid values and never raise.

### 6. Instant commands

`partner/cua/instant.py` implements a small no-model grammar (`open`, `launch`,
`screenshot`, `wait`, `scroll`, `press`/`key`, `type`/`paste`, `click`,
`double`) that maps to one `computer_use` action through the same service,
approval and risk gate. `confirm` forces manual pending even in auto mode, and
`deny` is refused before any service call. Tests live in
`tests/test_cua_instant.py`.

Wiring status: the API is implemented and tested, but no production entry in
this repository calls `parse_instant`/`run_instant` yet; `/api/turn` still
routes CUA intent to the planner/AgentLoop. Wiring a chat-entry fast path is
left to the lead because it must use the caller's safety hooks and approval
wrapper; invoking `run_instant` from a layer that bypasses them would be a
safety regression. It adds no route, page or navigation entry.

### 7. Bridge stop/yield contract (local `partner-win` work, not in this repo)

Partner-side already implemented: per-action `POST /api/cua/actions/<id>/cancel`,
the `cancelled` terminal state, `cancel_requested` in heartbeat responses,
late-result rejection, and the planner stopping on a cancelled action. The
bridge token can register/heartbeat/poll/submit results but cannot approve and
has no bridge-authenticated stop endpoint.

The lead must implement in the Windows bridge:

1. **Listen-only input monitor** (low-level keyboard/mouse hooks) that ignores
   events injected by the bridge itself, never consumes user input, and runs
   while the bridge/desktop shell is active.
2. **Esc twice → stop.** Two Esc key-downs within about one second stop
   synthetic input, abort the current action and stop taking further actions
   for the current run; surface an honest cancelled/stopped result.
3. **Any real user mouse/keyboard input → yield.** Stop acting immediately,
   release held keys/buttons, do not continue to the next queued/planned action
   until a new user turn or explicit resume, and do not swallow the input.
4. **Honor `cancel_requested`** from heartbeats: abort the current action at
   once, release held inputs, do not execute the rest of the run, and do not
   submit stale results (the server rejects late results after cancellation).
5. **Report the stop to the partner.** Recommended minimal change: the
   `partner-win` desktop shell (which can hold a web session) calls the
   turn-level `POST /api/cancel/<job_id>` when it knows the job (this now stops
   the planning turn mid-flight via the cancel probe), and
   `POST /api/cua/actions/<action_id>/cancel` for the action the bridge is
   executing; the server cancels it and the planner stops on the cancelled
   status. The bridge must also keep its own stop flag so it does not
   poll/execute further. If the bridge cannot reach a web session or job id,
   adding a bridge-authenticated stop/yield report requires a partner-side
   route/state change that is **not** implemented here.
6. **Idle/model-streaming turns.** `cua_run` now passes a cancel probe backed
   by the safety kill switch and the job's `cancel_requested` flag
   (`tests/test_cua_cancel.py`), and the planner checks it between streamed
   chunks and rounds. A stop that arrives while a single model request is in
   flight takes effect when that request returns. A bridge that can only call
   the CUA action endpoints still cannot stop a turn with no in-flight action;
   that needs the turn-level channel or the bridge-authenticated report above.
7. **Pointer fallback for instant commands.** Instant `click` / `scroll up|down`
   without coordinates send no `x`/`y`; the bridge must use the current cursor
   position or return an explicit error.
8. **No new user-visible route/navigation.** Stop/yield stays bridge/desktop
   shell behavior. Approvals remain web-session/server-side only.

### 8. Tests and evidence

- `tests/test_cua_commands.py` — grammar, lenient parsing, strict validation,
  limits, streaming parser, mapping.
- `tests/test_cua_planner.py` — ordering, feedback, budgets, cancellation,
  modes, risk deny/confirm routing, streaming and non-streaming fallback,
  native tool-call compatibility, session projection.
- `tests/test_cua_planner_e2e.py` — real HTTP fake bridge: manual approval,
  auto approval through the service, risk-confirm forced to the web dock in
  auto mode, audit and screenshots.
- `tests/test_cua_engine.py` — config/env/engine resolution, planner vs
  AgentLoop routing, provider streaming seam (SSE deltas and fallback).
- `tests/test_cua_instant.py`, `tests/test_cua_safety.py` — instant grammar and
  risk categories.
- `tests/test_cua_cancel.py` — the production cancel probe (safety kill
  switch, job `cancel_requested`, error tolerance) and the `cua_run` wiring.
- Legacy `AgentLoop` CUA tests (`test_cua_chat_turn.py`,
  `test_cua_loop_max_steps.py`) pin `engine: "tool"` so they keep testing the
  original path; the default freefall path has its own tests.
- The CUA interface contract is
  [web-cua.md](../interfaces/web-cua.md).

## Consequences and limits

- The default engine changes model behavior for existing CUA users; `engine:
  "tool"` is the immediate rollback switch via config or
  `PARTNER_CUA_ENGINE=tool`.
- The planner is only as safe as the pipeline/approval beneath it. The risk gate
  is a deterministic extra layer, not a replacement for human approval in
  manual mode.
- The Windows bridge behaviors in section 7 are required for a reliable
  double-Esc/user-input stop. On the partner side, the safety kill switch and
  `POST /api/cancel/<job_id>` now stop a planning turn through the `cua_run`
  cancel probe, and action-level cancel stops an in-flight action; a
  bridge-only stop report still needs section 7's wire signal.
- `background` is a reserved, contract-level engine mode. The server accepts and resolves it explicitly, then fails closed with `cua_background_unavailable` (HTTP 501) before any bridge/pipeline call. No Windows bridge implementation or accessibility backend is included here.
- The core now provides an MCP stdio JSON-RPC server (`python -m partner.cua`) backed by `CuaService`; tools default to manual approval and `cua_run_task` remains explicitly unavailable without an entry executor.
- Instant commands are wired at the CUA entry fast path only when `instant=true` is explicitly configured and mode is `drive`; unmatched or non-drive requests continue through the planner. Safety hooks, approval wrapper and audit remain in the ToolPipeline.
- The internal web renderer now has an authenticated `/cua-live` projection with state JSON, SSE updates, CSRF-protected cancellation and an in-memory latest-frame endpoint. It projects `CuaService` state and does not create a second execution path.
- `cua.planner_model` is an optional Freefall-only model override; empty follows the chat model and the legacy `tool` engine is unchanged.
- `scripts/cua_bench.py` provides deterministic fake-bridge/scripted-model scenarios and explicitly does not claim provider latency unless a separately enabled live run records real responses.
- A Windows bridge may later push low-resolution JPEG/PNG frames at roughly 4–5 fps; the server validates and retains only one frame in memory. Bridge implementation and real-machine validation remain out of scope.

## Related records

- [0120 — CUA budget and lease heartbeat](0120-cua-budget-and-lease-heartbeat.md)
  (agent-loop budgets, non-idempotent recovery and receipt semantics remain in
  force; the current CUA defaults are `max_steps=64`, `max_seconds=1800`).
