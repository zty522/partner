# Web / QQ unified architecture (M1 / Section 10)

**Status:** `implemented_and_locally_accepted` (2026-09-26).

This document is the canonical architecture spec for the new Web
workbench + the retained QQ bot. The previous Markdown description is
replaced by code-level contracts in `partner/web/` and `scripts/messaging/partner_submit.py`.

## Entry chain

```
Web / QQ / partner_submit CLI
  → Application Service (partner/application/service.py)
    → Job / Flow (partner/index/job_repository.py + partner/event_fabric)
      → indexed read model (partner/index/*_repository.py)
        → artifact projection (share/projects/<project>/reports/)
```

The same Job drives both the Web SSE feed and the QQ delivery. The
`partner_submit` CLI never invents Job JSON, never writes inbox, never
touches the queue directly; it always routes through
`ApplicationService.submit`.

## HTTP API surface (Python, Flask optional)

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthz` | Liveness; returns workspace path. |
| POST | `/api/submit` | Accepts `{instance, request_id, message, project_id|mode, ...}`; returns `{job_id, flow_id, web_view_url, delivery}`. |
| GET | `/api/projects` | Enumerates PROJECTS from `partner.governance.instance_native`. |
| GET | `/api/jobs?project_id&limit` | List jobs (read-only). |
| GET | `/api/jobs/<job_id>` | Single job. |
| GET | `/api/jobs/<job_id>/timeline` | Timeline events. |
| GET | `/api/jobs/<job_id>/events` | SSE stream with `Last-Event-ID` cursor. |
| GET | `/api/jobs/<job_id>/run-trace` | 原始消息、实际 Flow 与 Event 元数据时间线。 |
| GET | `/api/jobs/<job_id>/run-trace/events/<event_id>` | 单个 Event 的脱敏输入/输出生命周期。 |
| GET | `/api/capability_matrix` | Surfaces the M0 matrix. |

## Authentication / authorisation

* CSRF token issued per session and required on every state-changing call.
* `PARTNER_WEB_AUTH_SECRET` must be set; otherwise state-changing
  endpoints return 503.
* Origins must match `PARTNER_WEB_ALLOWED_ORIGINS` (defaults to
  `http://127.0.0.1:8765` + `http://localhost:8765`).
* Default bind is `127.0.0.1:8765`. Binding to anything else requires
  `PARTNER_WEB_ALLOW_PUBLIC=1`.
* Secrets are never echoed in JSON responses (`intent_contract_json`,
  `metadata_json`, `attachments_json` are redacted on `/api/jobs`).

## Idempotency

* `request_id` is the idempotency key. Same key + same payload returns
  the same `job_id` (enforced by `JobRepository`).
* Same key + different payload returns 409 (`ConflictError`).

## Channel delivery semantics

* `POST /api/submit` returns `delivery.web=pending` and
  `delivery.qq=n_a` (or `pending` when `--reply-to qq` is requested).
* The Web SSE stream is the canonical progress surface; QQ ACK is
  recorded separately. Both delivery statuses are surfaced independently.
* When QQ delivery fails after retries, the failure is recorded honestly
  (no silent "ok"); the Web surface still reports progress.
* `channel=web` is a pull-channel projection. `delivery.send_text` records
  `web_visible=true` with a `run_trace` receipt and never places the Web
  operator identity into the QQ outbox. Cycle settlement persists
  `delivery_state=web_visible`; it does not claim that a person read it.
* `--commands-only` connects the QQ Bot for interactive trace queries but
  disables proactive outbox draining. Its readiness state is
  `ready_commands_only`, so operators cannot confuse it with full delivery.

## 当前前端

React/TypeScript 生产 bundle 已构建到 `partner/web/static/`。会话与任务页直接读取 per-Job Event run trace，展示原始消息、意图契约、实际 Flow、节点状态、Event 输入输出、终态记录、项目/主动学习/自进化/交付四条结果链和产物。QQ 的 `/status`、`/last`、`/job`、`/flow`、`/events`、`/event`、`/result` 与网页使用同一 Job/trace 真值。

启动与查看步骤见 `docs/operations/how_to_view_partner_runs.md`。

## Verification commands (next run, not tonight)

```bash
PARTNER_WEB_AUTH_SECRET=$(openssl rand -hex 32) \
PARTNER_WEB_ALLOWED_ORIGINS=http://127.0.0.1:8765 \
PYTHONPATH=. python -m flask --app partner.web.app:create_app \
    run --host 127.0.0.1 --port 8765
```
