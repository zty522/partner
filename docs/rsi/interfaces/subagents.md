---
id: rsi_interface_subagents
title: 原生异步子 Agent、父审批门与 HUD 时间线
tier: L1
authority: canonical
updated_at: 2026-12-17
owner: partner
tags: [rsi, interface, subagents, approval, hud, async, audit]
schema_ref: ""
max_chars: 9000
---

# 原生异步子 Agent + 父审批 + HUD

子 Agent 是 **Partner 自己的运行时**（`partner/subagents/**`）：独立会话/任务/上下文/工具权限；不接 DSH、Codex、Claude Code、ACP 等外部 agent。
父对话**不阻塞**：spawn 立即返回，父会话可继续接收用户消息并处理新任务；多个子 Agent 可并行。

## 状态机与持久化

- 状态：`queued → running → waiting_parent_approval → approved → done`；另有 `waiting`（pause）、`rejected`（可 continue/close）、`interrupted`/`failed`（可 retry）、`cancelled`（终态）。
- 完成一律先进入 `waiting_parent_approval` 并生成 pending 审批；`accepted=False`，**不会静默接受**；父/人显式 `approve` 后才 `accepted=True` 并进入 `done`。
- 树形命名：`parent`、`parent/child`、`parent/child/grandchild`；默认 `maxDepth=1`、`maxActive=8`（可配置、共享容量；`waiting_parent_approval` 不占 active 槽）。
- 持久化：`<workspace>/state/subagents/` SQLite（schema v1 + migrations、事务/CAS、审计）；重启后活跃孤儿 → `interrupted`（可 retry），待审批队列保留；孤儿回收在 manager 构造/`recover()` 时（app 启动提前 bootstrap）。
- 父 Agent 能力：`spawn`（非阻塞）、`send/steer`、`interrupt`（当前 turn 边界生效，可重试）、`cancel`、`retry`、`pause/resume`、`continue`（反馈继续）、`close`、`list/status/result/messages`；`wait_agent` 仅显式可选（capped），绝不默认阻塞父会话。
- 子 Agent 不越权：默认 runner 仅只读工具（`fs_read/fs_list`），写/执行/修改 `config/approval_policy.json` 等被拒；子 Agent 不能改父配置/审批策略/裁判/账本。
- 审计：spawn/start/message/approval/interrupt/cancel/retry/continue/close/recover 等全审计（敏感字段脱敏）。

## 父审批门

- 完成审批记录：`approval_id`、`subagent_id/agent_name`、`requires_human`、`status`、`reason`、`feedback`、`decided_by`、时间/结果。
- 正常完成：`actor="parent"` 可 approve/reject；reject 可带 `feedback`（`continue_child` 把反馈送回子 Agent 继续 attempt，或 `close` 关闭）；未经审批不接受结果。
- 高风险：`requires_human=True`；`actor="parent"` 被拒（409 `ERR_HUMAN_APPROVAL_REQUIRED`，审计 `approval.blocked`），仅 `actor="human"`（Web 用户）可决定。
- 父空闲时可用 `wake_hook` 触发父会话新起一轮/入队；忙时排队；默认只入队、不阻塞；`wake_hook` 未接真实模型 turn 时属 gap。

## API（`partner/web/subagent_api.py`，已由 app.py 注册；Web session + CSRF）

| 方法/路径 | 用途 |
|---|---|
| `GET /api/subagents` | 子 Agent 列表 + `parents` + pending `approvals` + `server_time` + `capacity` |
| `POST /api/subagents` | spawn（`prompt/title/parent/parent_session_id/name`，非阻塞；201） |
| `GET /api/subagents/approvals`、`GET/POST /api/subagents/approvals/<id>` | 审批队列/决定（`{approve, actor: parent|human, reason, feedback, continue_child}`） |
| `GET /api/subagents/audit` | 审计轨迹（`limit`） |
| `GET /api/subagents/<ref>[/result|/messages]` | 详情/结果/消息（`<ref>` 支持 id 或树名） |
| `POST /api/subagents/<ref>/{messages,send,interrupt,cancel,retry,pause,resume,continue,close,wait}` | 父/用户操作（幂等；错误 400/404/409） |

父 Agent 工具（`partner/subagents/tools.py`，可注册进父 pipeline）：`spawn_subagent`、`send_message`、`interrupt_agent`、`cancel_agent`、`wait_agent`（唯一阻塞/显式）、`list_agents`、`approve_subagent`。

## HUD 时间线

- 前端：`components/SubagentTimeline.tsx`（纯展示 + 回调）+ `components/Subagents.tsx`（`/agents` 页面轮询 `/api/subagents` 与 `/api/subagents/approvals`）。
- 每个子 Agent 一条分支：启动/运行中/等待/审批中/完成/失败/取消/已拒绝/已中断、等待分钟、断线红叉、父子关系、父会话“继续工作中/空闲”；
  点击节点打开子会话消息/结果（`onSelect` + `GET /api/subagents/<ref>`）；允许/拒绝（带反馈）/打断/取消；高风险标「需人工审批」并以 `actor:"human"` 提交。
- 导航：侧边栏「子 Agent」（`/agents`）；测试 `SubagentTimeline.test.tsx`（13）与前端全量。

## 已知限制

- 默认 runner 的 interrupt/pause 在模型步边界生效（在途单次 HTTP 不取消）；attempt 2 复用同一子会话（保留上下文）。
- 真实 LLM 端到端、真实 OS 进程 kill、跨进程并发 manager、长稳压测未做（测试用 FakeRunner/scripted provider + `crash()` 模拟）。
- 高风险审批走独立子 Agent 审批队列/HUD，未镜像进 `/api/agent/approvals` 或 CUA 审批坞；父空闲自动起轮仅提供 `wake_hook`。
