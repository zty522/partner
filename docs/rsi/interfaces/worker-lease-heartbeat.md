---
id: rsi_interface_worker_lease_heartbeat
title: Worker 租约心跳与中断恢复语义
tier: L2
authority: canonical
updated_at: 2026-12-16
owner: partner
tags: [rsi, interface, lease, heartbeat, recovery, worker, task-graph]
schema_ref: ""
max_chars: 30000
---

# Worker 租约心跳与中断恢复

适用范围：`shared` Executor slot（`EventWorker`）运行 Job 期间的 DB Job lease（`jobs.lease_owner/lease_expiry/fencing_token`）
与 task-graph lease（`state/tasks/<root_job_id>.json`）。2026-12-16 桌面 Excel 事故后重写。

## 心跳语义（`partner/runtime/lease_heartbeat.py` + `worker_lifecycle._run_with_lease`）

- 正常每 **10s** 续期；心跳线程由 `LeaseHeartbeat` 驱动，每轮检查 DB lease 与 task-graph lease。
- **短暂失败（transient）**：`renew_lease` 抛异常（SQLite busy/locked、IO、文件锁等）→ **不取消** 在途 Job；
  记 warning（异常类型/消息/age），按 `2s → 5s → 10s` 重试。
- **明确丢失（lost）**：`renew_lease` 返回 False/抛 `LeaseLostError`（owner/fencing 不匹配或 `cancel_requested`），
  或 `scheduler.renew` 返回 False（task owner/expiry 不匹配）→ 立即取消当前 Job 任务（记 warning + 原因）。
- **安全期**：持续短暂失败超过 `lease_seconds - 20s`（DB 300s → 280s；task 120s → 100s）→ 视为丢失并取消，避免双主。
  安全期从最近一次成功续期起算；成功续期后重试计数清零。
- **诊断**：`scheduler.renew` 返回 False 时记录 `job/root/task/worker/current_owner/current_expiry/now/status`；
  异常记录 traceback；DB 续期异常记录 `job/owner/token/异常类型`。旧实现静默吞异常（`except Exception: return False`）已删除。
- **slot 存活**：租约丢失只取消当前 Job；`_run_with_lease` 捕获该 `CancelledError` 后返回，worker 线程继续领取下一个 Job
  （旧实现把 `CancelledError` 抛出线程导致 `Exception in thread partner-executor-N` 且 slot 永久消失）。
- 租约丢失后 `_finish_scheduled_job` 不把 task 立即置 ready/完成，留给租约过期恢复，避免旧 handler 线程尚未结束时被重放。

## 恢复/重放顺序（`worker_checkpoint.run_job_checkpoint`）

当 Flow 存在 `current_event_id` 且无 `waiting_task_id` 时，按以下顺序处理：

1. ledger 已有 terminal summary 且节点 ready → 直接结算。
2. Flow `node_outputs[node_id]` 已有输出 → 按已有输出结算（成功/失败），不重放。
3. `computer_use.run` 且 `<workspace>/state/cua/turn_results/<job_id>.json` 回执的 `event_id` 匹配 → 按真实回执结算，
   继续 verify/compose/send，不重放。
4. 事件定义 `idempotent=False`（含 `computer_use.run`）且无结果 → 写 `blocked`（`recovery/non_idempotent_unknown`，
   `requires_human=true`），**不自动重放**。
5. 幂等事件且无结果 → 写 `cancelled`（`recovery/interrupted_idempotent`）并重放。
所有分支均记录 warning（job/event/node/event_type/source/reason）。

## 测试与证据

- `tests/test_lease_heartbeat.py`：短暂异常重试/恢复、明确丢失、安全期超限、scheduler 诊断、slot 存活、`_finish_scheduled_job` 跳过。
- `tests/test_cua_recovery.py`：回执写入/读取/事件匹配、`node_outputs`/回执结算、`computer_use.run` 非幂等。
- 证据：`docs-local/evidence/20261216-desktop-excel-fix/`（含临时 DB 写锁复现 `OperationalError: database is locked`、
  真实桌面建表复验）。
