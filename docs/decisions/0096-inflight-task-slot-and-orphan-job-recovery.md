# ADR 0096：资源缩容不得抢占在途 Task，重启孤儿必须释放 Job

状态：accepted  
日期：2026-09-11

## 背景

清理后对五实例进行真实 QQ 上下文验收。主机动态容量在运行中由 5 降到 4；02 与 05 的 inbox 已被消费、长模型调用已经开始，但它们的 legacy native phase 仍是 `WAITING/WAIT_TASK`。旧调度只看 phase 与未读 inbox，把这两个进程当成可回收监听器，随后 Task 被启动恢复逻辑标为 `runtime_restart_orphaned`。

第二个问题是：Application 仍等待已经退出的 native owner 消费该终态，因此旧 Job 永久 `running`，同项目新 Job 永久 `queued`。

## 决策

1. `TaskInstance.status/completion_status in {pending,running,planning,executing}` 是在途执行的权威证据。资源容量缩小时必须保留这些实例，即使 native phase 尚未同步。
2. 容量下降只阻止新监听器/新任务入场，不中断已经开始的 LLM、工具或终态收敛。
3. `runtime_restart_orphaned` 是恢复器写出的明确失败终态；Application 不再等待不可能发生的 owner 回执，而是如实关闭旧 Job、发送失败叙事并释放下一 Job。
4. 不把该失败重写成成功，不删除原 Task、Episode 或 Job 证据；重跑创建新的 Job/Task。
5. 若 Task 已在重启前写出完整 accepted Receipt，而 native owner 重启后处于 `BLOCKED`、无 pending message 且仍绑定该 Job，则 Receipt 可恢复 Job completed；新的 supervisor reason 或旧 `last_task_id` 不得覆盖更强的终态证据。

## 验证

- 新增回归：native phase 仍为 WAITING 但存在 pending Task 时，容量 5→4 仍保留该实例。
- 新增回归：restart orphan 关闭旧 Job，下一同项目 Job 可立即 dispatch。
- 聚焦结果：`benchmark/test_project_application_service.py` + `benchmark/test_runtime_spawn_architecture.py` 最终为 `39 passed in 8.27s`。
- 真实重跑中容量再次 5→4，02 与 05 保持原 PID 和 pending Task，未再次产生 restart orphan。
- 03 在重启前已有 accepted Receipt、重启后 Job 一度滞留 running；新恢复规则将其投影为 completed，随后 PDF 获真实 QQ ACK。

## 边界

本 ADR 证明的是调度与 Job 恢复语义，不单独证明五个业务项目、主动学习或 Partner 自进化已经成熟。业务结论仍以各 Task 的真实动作、产物、Receipt 与 QQ ACK 为准。
