---
id: adr_0120_cua_budget_and_lease_heartbeat
title: 0120 — CUA 步数预算/强制结论与租约心跳区分短暂失败
tier: L2
authority: canonical
updated_at: 2026-12-16
owner: partner
tags: [adr, architecture, cua, agent-loop, lease, heartbeat, recovery]
schema_ref: ""
max_chars: 30000
---

# 0120 — CUA 步数预算/强制结论与租约心跳区分短暂失败

> 状态：decision（2026-12-16）
> 触发：用户 18:02「让他在桌面建一个表格结果失败了」；桌面上文件其实已建成。
>
> 2026-12-22 更新：CUA 默认引擎已改为 Freefall 行命令 planner；其步数默认 64、clamp [8, 400]，
> 墙钟预算默认 1800 秒。本文的 AgentLoop 强制结论、非幂等回执与租约心跳决定在 `engine: "tool"`
> 路径和恢复路径继续有效。见 [0125 — Freefall-style CUA planner](0125-freefall-cua-planner.md)。

## 背景

- 根因 A：CUA `chat_runner` 未传 `max_steps`，沿用 AgentLoop 默认 8 步；第 8 步 `local_run` 已成功创建 xlsx，
  但 for-else 直接判 `max_steps`、模型没有机会写最终答复；`cua_run` 要求 `status=="done"` → flow failed、气泡 error。
- 根因 B：心跳把任何 `renew_lease` 异常（如短暂 SQLite 写锁 `database is locked`）静默视为租约丢失 → 取消在途 CUA turn；
  handler 线程随后完成但结果丢弃；租约过期后另一 slot 重领 job，恢复路径把 `computer_use.run` 当幂等事件取消并重放整轮
  （CUA local_write/local_run 非幂等），重放又耗尽 8 步 failed。

## 决定

1. AgentLoop 默认 8 步不变；CUA 路径预算默认 16，`PARTNER_CUA_MAX_STEPS`/`config/cua.json.max_steps` 可覆盖，clamp [8,40]。
2. 步数耗尽后做一次 `tools=None` 的强制结论调用；非空文本 → `done` 正常交付；异常/空文本 → 保留 `max_steps` 原语义与 error。
3. 心跳区分 transient（异常，重试 2/5/10s，安全期内不取消）与 lost（显式 False/owner 不匹配/超安全期）；记 warning 诊断；
   租约丢失只取消当前 Job，worker slot 继续运行；租约丢失不立即重排 task。
4. `computer_use.run` 标记非幂等；`cua_run` 返回前落盘 turn receipt；恢复依次认 ledger summary、node_outputs、CUA 回执，
   非幂等无结果则 blocked 不重放；幂等无结果才 cancelled+重放；全路径记日志。

## 代价/边界

- 强制结论让所有 AgentLoop 消费者在步数耗尽时多一次无工具 LLM 调用（可能把原 max_steps 变 done）；这是有意的诚实交付改进。
- 非幂等 CUA 事件在真正中断且无回执时变为「blocked 需人工核验」而非自动重试；避免重复桌面副作用，但需要用户/运维处理。
- 回执文件为每 job 一个 JSON（最新事件）；不同 event_id 不匹配会被忽略，避免旧结果误用。
- 安全期基于本地最近成功续期时间；若时钟严重跳变仍可能提前/延后判定，但不会在明确 lost 时继续运行。
- `computer_use.run` 改为非幂等使 event catalog 版本由 `52cb64c0763f455a` → `5feed1bb8e51c2b2`；
  `scripts/frozen_contracts.json` 已按 `tools/freeze_contracts.py --write` 重冻结（`tests/test_frozen_contracts.py` 8 passed）。
- 未改 API、未新增服务/定时器；轮询沿用现有 worker 心跳。

## 证据

`docs-local/evidence/20261216-desktop-excel-fix/`（根因日志、DB 写锁复现、真实桌面建表复验、CI）。
