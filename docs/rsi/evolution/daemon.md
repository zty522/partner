---
id: rsi_evolution_daemon
title: 后台自主进化运行时（daemon / lease / quiet gate）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, evolution, daemon, autonomy, lease, checkpoint]
schema_ref: ""
max_chars: 16000
---

# 后台自主进化运行时（G14）

自进化周期由**独立进程**运行，不占用用户 Job/Executor：

```bash
python -m partner.evolution.daemon --workspace <ws> --interval 30
python -m partner.evolution.daemon --workspace <ws> --once
```

## 单主租约

- `<ws>/state/evolution/daemon_lease.json`：owner_id/pid/acquired_at/expires_at；
- 活跃租约被占用时第二个 daemon `acquire()` 抛 `DaemonBusy`（`tick()` 返回 busy，不抢跑）；
- 进程崩溃后租约过期可被新 daemon 接管（stale lease takeover），状态中 `running/checkpointed`
  会在下一次 tick 记 `recovered` 并从 checkpoint 继续。

## 静默门槛（先等用户）

`user_activity(workspace)`：

- 存在 `queued/running/claimed` 的 Job → `user_job_active`，**不执行**；
- 最近 `PARTNER_EVOLUTION_QUIET_SECONDS`（默认 90s）内有用户对话更新 → `recent_user_activity`；
- 否则 quiet，允许一个 bounded cycle。

门槛不通过时状态为 `waiting_user` 并记 `gated` 事件；不阻塞、不轮询用户 Job 内部状态。

## 状态机 / checkpoint / 恢复

`idle → waiting_user → running(cycle) → completed`；异常 → `error`；预算耗尽 → `budget_exhausted`。

- 每个 cycle 前后写 `daemon_state.json.checkpoint`；runner 收到 `should_pause()`，
  周期中如出现新的用户活动 → `checkpoint_paused`，状态 `paused(reason=user_activity)`；
- 用户安静后下一次 tick 自动 `resumed_after_quiet` 并继续；
- `pause(reason)` / `resume()` 支持人工暂停；`--once` 用于运维/测试单步执行。

## 预算与事件

- 每日 cycle 上限 `max_cycles_per_day`（默认 24）、单 cycle 超时与间隔可配；
- 每次转换 append `state/evolution/daemon_events.jsonl`
  （lease_acquired/released、gated、cycle_started/completed/failed、checkpoint_paused、
  recovered、resumed_after_quiet、budget_exhausted、stopped）；
- 成功 cycle 摘要 append `state/evolution/daemon_cycles.jsonl`。

默认 cycle（未注入 runner）只做**确定性、生产安全**动作：刷新 usage 候选 backlog 并记录摘要；
真正的候选/benchmark/知识流程由 G15 控制台或运维注入 runner，daemon 只负责调度、门槛和证据。

## 与前台的关系

- daemon 不在 web/executor 进程内运行；用户 turn 的响应路径不等待 daemon；
- 用户 Job 活动不会因为 daemon 被阻塞；daemon 在用户安静时才执行 bounded cycle；
- 生产应用仍需 G7 的 benchmark 门禁与显式审批，daemon 默认不 apply 候选。

## 验收

`tests/test_evolution_daemon.py`：单主租约互斥；用户 Job 运行时 gated、结束后 cycle 执行；
周期中新活动 checkpoint_paused、安静后自动 resume；崩溃后 stale lease 接管 + recovered；
预算耗尽/人工 pause/resume；默认 cycle 刷新 usage backlog。
真实 workspace `--once`：cycle 完成，`daemon_events.jsonl` 记录 cycle_started/completed/lease_released。
