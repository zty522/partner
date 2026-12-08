# 2026-09-16 Codex：索引、记忆消费与 01/02 验收准备

本次直接修改代码，目标是准备 01 项目周期自进化和 02 本地资料学习自进化。没有给生产实例发送验收消息，没有启动两实例完整实验，也没有宣称候选已经改善生产。原工作区大量未提交变更保留。

## 实际改动

- `index/stream_projection.py`：Event/Summary/WorkItem/Memory 的增量 JSONL → 本机 ext4 SQLite 投影；水位与数据同事务提交，残缺末行等待补全，坏行报错而不吞掉。按事件、Flow、项目先筛选再取结果；去掉全局 monkey patch 缓存和截断历史语义的实现。
- `index/resource_catalog.py`：文件元数据/内容索引、显式维护、预算点读和读取记录；Flow、证据包、机会、后台任务、认知档案与项目产物写入登记。Job 状态和延续轮计数改查 jobs.db。普通 Event 不负责首次全库重建。
- 文档按已有文档目录选择后有界读取；代码/测试、报告历史与自进化证据检索改走索引。当前任务输出目录允许最多 2,000 个条目的有界发现，并记录 artifact_read_receipt；单文件机械检验最多 32 MB，超限需专用验证器，不能算通过。
- `memory/event_memory.py`：同 ID 最新版本、撤销、替代、项目作用域过滤；项目 LLM 真实收到 lesson/habit/preference；输出只能引用实际提供的 ID。usage 记录与 Event 终态通过 usage_outcomes 关联。模型自述使用不等于因果收益，记录 `causal_improvement_verified=false`。习惯仍需不同 Flow 的可信效果证据；成长仍需匹配对照，不因读过资料自动激活。
- `learning_improvement_cycle@1.2.0`：recall → local_read → local_compare → evidence_seal → opportunity_assess → opportunity_select → experiment_request → outcome_settle → memory_consolidate → finish。旧 1.1.0 保留用于恢复。来源限定 workspace/external，最多 3 个文件，文本 16 KB/PDF 前 3 页；引文必须出现在实际读取内容；对照本地源码后才能提出采用实验。
- 主动学习记录包含实际节选、来源元数据和节选摘要；不得把节选宣称全文。机会选择只取本 Flow 产生的机会，实验绑定精确 bundle；结算读取真实子 Flow 记录，消除旧历史候选混入及占位成功。
- Application 先提交权威 jobs.db，再导出 JSON；JSON 导出串行、可重试，9p I/O 期间不持有 jobs.db 事务锁。新建报告/下一轮 Job 与拥有租约的 checkpoint 分离，避免拿父任务租约写子任务。保留 owner/fencing/取消守卫。
- 重新保护 matched_execution.py 和 evolution_experiment.py：自动候选不得改写评价自己的实验执行器；Codex/Hermes 监督修复仍可直接修改，需单独回归。

## 索引覆盖与限制

维护入口：`PYTHONPATH=. python scripts/governance/refresh_resource_indexes.py --workspace ~/partner_workspace --repo ~/partner`；全 external 扫描需显式加 `--external`，普通事件不调用。

实机已导入 940 个代码/测试/脚本、243 个文档、178 个后台任务、3 个 Flow、1 个 bundle、1 个 opportunity、3 个 cognition 条目；Event 约17 MB、Summary约62 MB、WorkItem约86 MB，以及已有记忆日志均已有持久化水位。external 首次扫描登记8,680条后因耗时停止，**不是完整 external 覆盖验收**。进程曾处于 `p9_client_rpc` 等待，但不能仅据此断言死锁；已登记数据保留。增量索引减少重复历史读取，不能消除所有 Windows 文件访问延迟。

外部编辑器写入代码/文档不会自动被本进程发现：验收前必须显式刷新；运行时已接入的生产写入点会登记。附加日志假设 append-only，原地改写同一 inode 的旧内容需要维护重建。查询有窗口，目录选择是候选集而非全库穷举。此次迁移覆盖上述实际热路径，不能据此宣称所有旧治理/工具代码都不存在直接读文件。

## 验收证据

测试结果以同目录后续追加记录为准。新增测试覆盖：跨工作区隔离、Summary 完整与新鲜度、坏行/半行水位、精确 Flow 检索、记忆撤销和项目隔离、记忆实际进入提示词及终态关联、真实本地读取与伪造引文拒绝、预算实际读取和版本兼容。

旧 `test_sprint36_pure_event_runtime.py` 的两个 submit 测试在本次扩大回归中失败：未固定意图模型，实际未生成队列 Job；其余耗时执行已中断。没有宣称全仓测试通过。独立的近期 Job/Flow 回归另行验证，不能用旧测试失败隐瞒为“全部通过”。

生产 workers 没有在本次重启；Hermes 验收前检查队列为空后受控重载，避免旧进程继续运行旧模块。


## 最终聚焦验证

`PYTHONPATH=. pytest -q benchmark/evolution/test_autonomous_cycle.py benchmark/runtime/test_request_budget.py benchmark/indexing/test_indexed_consumption.py benchmark/cognition/test_cognition_context.py benchmark/cognition/test_cognition_mirror.py benchmark/projects/test_project_cognition.py benchmark/runtime/test_runtime_status_context.py benchmark/runtime/test_job_chain_20260916.py benchmark/evolution/test_codex_evolution_guards.py benchmark/evolution/test_improvement_infra_20260916.py benchmark/indexing/test_index_infrastructure_20260916.py benchmark/evolution/test_self_evolution_infra_20260916.py`

结果：**112 passed，76.49秒**。回归修复了同轮发现的父租约写新Job错误、旧测试未按新契约领取租约、认知档案索引fixture未初始化，以及上下文长度超限。原有断言继续保留，不通过放宽断言取得通过。

[交给Hermes的完整执行提示词](../handoff/hermes_01_02_full_acceptance_20260916.md)。
