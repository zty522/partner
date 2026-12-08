# Event 运行日志

## 目标

Partner 为每个 Application Job 生成一份可直接阅读的运行投影，回答四个问题：收到什么消息、选择了什么 Flow、每个 Event 实际收到什么输入、每个 Event 实际返回什么输出。权威事实仍是 Event Ledger、Event Flow state 与 Job Repository；运行日志不参与调度和裁决。

## 统一写入点

所有语义 Event 都必须经 `EventFlowRunner.run_ready_node` 执行。Runner 在这个共同边界调用 `partner.runtime.event_run_log.EventRunLog`，因此现有和未来 Event 无需各自复制日志代码，也不能选择性遗漏失败或等待状态。

Application intake 另记录原始消息、最终 intent contract 和最初选中的 Flow。子 Flow 第一次执行时由 Runner 写入自己的冻结 Flow 定义。

## 每 Job 文件

目录为 `state/run_logs/<job_id>/`：

- `events.jsonl`：机器可读的追加记录；
- `RUN_LOG.md`：与 JSONL 同源的人类可读记录；
- `flow_<flow_id>_<flow_type>_<version>.json`：每个实际 Flow 的版本化节点图快照。

Event 记录包含时间、Job/Flow/Node/Event 标识、Event 类型、尝试次数、状态、耗时、输入或输出，以及原始对象摘要。生命周期为 `started -> waiting? -> finished`；重试另记 `retry_scheduled`。

## 边界与可靠性

- 写日志失败必须 fail-open，不能改变业务 Event 结果。
- key/token/password/cookie/authorization 等字段递归脱敏。
- 字符串、集合和递归深度有上限；截断对象保留 digest。
- 后台 Event 的同一 Event ID 可能被轮询数百次。日志只保留第一次 `started`、第一次 `waiting` 和最终 `finished`，避免重复相同输入输出；Event Ledger 仍保留权威状态。
- 文件追加使用进程锁、flush 与 fsync，支持多个 worker 写同一 Job。

## 2026-09-26 真实验收

Job `job_7755e4e955f548c5` 在实例 02 对 `molecular_generation` 做单轮、只读 receipt 计数。它只创建父 `project_cycle` 与一个 `project_cycle_round`，执行 39 个 Event；第二/第三轮和 PDF 节点均被 Flow gate 跳过。日志为 82 行：1 个 intake、2 个 Flow plan、39 个 started、1 个 waiting、39 个 finished。JSONL 约 3.0 MB，Markdown 约 3.5 MB；未检出已知 API key 前缀或 Authorization 明文。

