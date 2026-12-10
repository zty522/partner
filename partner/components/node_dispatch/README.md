# node_dispatch

任务图节点派发的**可发现契约**组件（kind=capability）。

- 提供：`node_dispatch:scheduler@1`
- worker 认领：`TaskScheduler.claim_next(dispatch="job")`
- root Job 节点总是可认领；非 root 节点仅限 `metadata.execution="scheduled"` 的图；
  投影节点（flow/plan 镜像）永不派发；inline workflow 由调用线程执行。
- 节点执行经 kernel 端口 `node_step_executor` / `graph_run_recorder`（runtime 不向上依赖
  orchestration）；执行完成写回任务图并触发依赖就绪。
- 它只描述契约，不执行节点；实际实现在 `partner/runtime/event_worker.py`。
