# task_scheduler

任务图调度的**可发现契约**组件（kind=capability）。

- 提供：`task_scheduler:scheduler@1`、`task_store:json_store@1`
- 语义：任务图存在 `<workspace>/state/tasks/*.json`；认领要求任务 `status=ready`；
  租约字段 `lease_owner / lease_expiry / fencing_token`；同一 Job 由 per-Job 权威租约
  （`JobRepository.claim_job` + fencing）保证单主执行。
- 它**不执行**认领、不改调度器：真正的调度仍在 `partner/orchestration/scheduler.py` 与
  `partner/runtime/event_worker.py`。自进化可以读这里的契约来决定是否修改调度相关组件。
