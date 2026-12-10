---
id: rsi_interface_evolution_api
title: 进化运行时与控制台 API
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, evolution, api, sse, console]
schema_ref: ""
max_chars: 40000
---

# 进化 API（控制台与外部程序共用）

版本前缀 `/api/evolution/v1`；事件流用 SSE，断线可用 `since_seq` 重连。

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/status` | daemon 状态、静默门槛、下次计划、当前 step |
| GET | `/runs?limit=` | 进化周期列表（触发原因/结果/时间线） |
| GET | `/runs/{id}` | 单周期详情（step/候选/证据/回滚） |
| GET | `/runs/{id}/events?since=…` | SSE 事件流 |
| POST | `/trigger` | 立即进化（受静默门槛约束） |
| POST | `/pause` / `/resume` | 暂停/恢复 daemon |
| POST | `/runs/{id}/approve` / `/reject` | 审批候选 |
| POST | `/instruct` | 给 evolution 留指令（进 inbox） |

鉴权：web cookie 或 token；审批动作写审计事件。契约 schema 随 G14/G15 落地。
