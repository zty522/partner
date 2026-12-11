---
id: rsi_evolution_runtime_wiring
title: 用户信号/偏好/灰度/自动 lab 的运行时接线
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, evolution, runtime, feedback, flags, auto-lab]
schema_ref: ""
max_chars: 9000
---

# 运行时接线（2026-12-11）

## Web API

- `POST /api/feedback`：记录用户反馈/需求/能力缺口/结果反馈；
  - 必须显式传 `consent`（none/improve/personalize/both），默认 none；
  - `privacy` 默认 private；`user_scope` 取自当前 web 会话主体；
  - 只进入受治理信号层，不直接改产品。
- `GET /api/runtime/flags`：返回当前 cohort 的 feature flag 配置与
  `enabled_for_cohort`；用于灰度/诊断。

## 偏好

Web turn 在创建 Job 前读取 `consent_personalize` 偏好，写入 contract 的
`user_preferences`/`response_style_hint`；消息合成只把它作为表达偏好，不改变事实/质量结论。
没有偏好信号时使用默认（normal/zh）。

## 自动 lab

executor 在非 self-evolution Job 失败并写 terminal trace 时，如果环境变量
`PARTNER_AUTO_LAB_RUNTIME=1`，会调用 `auto_lab.maybe_trigger_runtime_auto_lab`：
- 每天最多 2 次、冷却 6 小时；
- 只启动 self-evolution lab（`apply_production=False`），不自动应用；
- self-evolution Job 自身失败被排除，避免递归；
- 生产启动脚本默认开启（`PARTNER_AUTO_LAB_RUNTIME` 未设置时取 1）；可用
  `PARTNER_AUTO_LAB_RUNTIME=0` 关闭。

## 尚未接线

- `/api/feedback` 还没有对应前端表单/按钮（当前可由 API 调用）；
- feature flag 只提供读取 API，尚未有产品功能按 flag 分流；
- docs 更新仍由 docs 闭环工具/审批触发，用户反馈不会自动改公共 docs；
- feature 复合候选只 staging，未接入生产应用。
