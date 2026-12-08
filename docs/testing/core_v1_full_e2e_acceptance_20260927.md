# Partner Core v1 完整端到端真实验收（2026-09-27）

## 结论

实例 02 的最终验收 Job `job_f2a8f02a58c54b14` 已从一条真实消息开始完整结束。根 Flow `flow_b30070ea20ad41a6`、两个项目轮、主动学习、PDF 报告和自主自进化共 6 个 Flow 全部为 `completed`，所有 Flow 的 `failed_node_ids=[]`。根 `completion.json` 记录 `project_rounds=2`、`delivery_verified=true`、`report_required=true`、`post_run_audit_completed=true`、`evolution_status=completed`。

这次验收中的结果总结、运行总结、图件、PDF、阶段消息和自进化终态消息均由 Partner Event 产生。Codex 只修复框架缺陷、提交起始消息并监督证据，没有代写或代发上述业务产物。

## 完整路径

1. `partner_submit.py` 向实例 02 提交带 Web+QQ 双通道约束和显式 QQ 收件人绑定的消息。
2. 根 `project_cycle` 生成第一轮设计，子 Flow `flow_6c54c10dd6ca4205` 执行冻结数据、分组切分和仅使用 `x1` 的 baseline。
3. 第一轮 Settlement 识别可由外部知识解决的缺口，触发 `active_learning` 子 Flow `flow_541d82c7ec554b9f`。
4. 主动学习 Flow 实际下载并提取 2 份 scikit-learn 来源，完成阅读、交叉核验、采纳、Commitment、handoff 和记忆更新。
5. 第二轮设计显式消费 handoff；子 Flow `flow_9b2d320076284ae6` 复用冻结数据与划分，只增加 `x2`，生成 candidate 与匹配对照。
6. 项目阶段消息经过事实审查，Web 生成独立可见回执，QQ 获得平台文本 ACK。
7. `pdf_report` 子 Flow `flow_edeb93ebd8564192` 由 Event 生成结果总结、运行总结、3 张图和 PDF，完成审查、渲染、质量检查与发送。QQ 回执包含 text、image 和 pdf 三种组件 ACK，`pdf_delivered=true`；Web 同步保留投影回执。
8. Experience、Growth、Habit 和 Seal Event 写入并冻结记忆后，Partner 运行后审计固定触发。
9. 审计只选择 Partner 自身机制问题，没有把项目 RMSE 当作自进化目标。`autonomous_evolution` 子 Flow `flow_7c2881dc1fe74784` 冻结测试，运行 baseline/candidate，审查、比较、应用、重载并做生产验证。
10. 最终摘要经过独立事实审查，Web 与 QQ 再次发送；QQ 获得终态文本 ACK。`finish` 只在阶段消息、PDF 和终态消息三组 ACK 齐全后完成。

## 项目迭代与主动学习结果

- baseline test RMSE：`1.7945356231445793`
- candidate test RMSE：`0.5293396458922692`
- RMSE 改善：`1.26519597725231`
- `learning_downstream_two.status=improved`
- `consumed=true`、`comparison_complete=true`
- 匹配对照：`/mnt/e/work/projects/partner_full_e2e_20260927_v15/comparison_report.json`
- 主动学习 handoff：`~/partner_workspace/state/event_runtime/work/job_f2a8f02a58c54b14/flow_541d82c7ec554b9f/learning_handoff.json`

主动学习审计为 `pass_with_warning`：实际来源下载、阅读、handoff 和下游消费均完成，但 `reading.json` 保留一次初始提取不完整的记录。该警告没有被隐藏，后续应把“读取深度”纳入主动学习 benchmark，而不能仅以文件存在判断学习质量。

## 自进化结果

审计发现不同 Event ID 携带相同大块输入输出时仍会重复写入日志。冻结测试包含一项修复测试和一项非回归测试：

- baseline：目标测试失败，其余 5 项通过；
- candidate：6/6 通过；
- matched comparison：`promoted`，无新增回归；
- release comparison：`validated_promote`；
- 生产文件：`partner/runtime/event_run_log.py`；
- Partner Event 首先把生产源码哈希由 `e007b75...` 变为 `59b840f...`；
- 新解释器加载验证 `all_ok=true`；
- rollback 为 `not_required`，生产补丁保留；
- 最终 `record.production_effective=true`。

本次正在运行的 worker 在补丁应用前已加载旧类，因此本 Job 的最终 `events.jsonl` 仍达到 27 MB。外部架构复核进一步发现，Partner Event 生成的首版候选只使用对象内 digest 集合，而生产 Runner 每个节点会新建 `EventRunLog`，首版测试没有覆盖这个生命周期。监督修复随后将 digest 索引改为持久、并发安全的 marker，并让 JSONL 与 Markdown 都引用重复的大 payload。两个独立 Python 进程的生产形态复核得到两行记录：第一行保留完整 50 KB payload，第二行只保留相同 digest 的 reference，最终 JSONL 为 21,007 bytes。验收回执在 `~/partner_workspace/state/acceptance/event_run_log_persistent_dedup_20260927/acceptance.json`。因此，本轮证明“Partner 找到真实问题并完成一轮候选实验和应用”，最终生产修复仍包含监督硬化，尚不能称为完全无人监督自进化成功。

## 消息、报告与可观察性证据

- 运行日志：`~/partner_workspace/state/run_logs/job_f2a8f02a58c54b14/RUN_LOG.md`
- 原始 Event JSONL：`~/partner_workspace/state/run_logs/job_f2a8f02a58c54b14/events.jsonl`
- 结果总结：`~/partner_workspace/state/event_runtime/work/job_f2a8f02a58c54b14/summaries/结果总结.md`
- 运行总结：`~/partner_workspace/state/event_runtime/work/job_f2a8f02a58c54b14/summaries/运行总结.md`
- PDF：`~/partner_workspace/state/event_runtime/work/job_f2a8f02a58c54b14/项目进展报告.pdf`
- 阶段消息 ACK：`state/cycles/job_f2a8f02a58c54b14/text_ack.json`
- PDF ACK：`state/cycles/job_f2a8f02a58c54b14/report_ack.json`
- 自进化终态 ACK：`state/cycles/job_f2a8f02a58c54b14/final_ack.json`
- 完成结算：`state/cycles/job_f2a8f02a58c54b14/completion.json`
- 网页查看：`http://127.0.0.1:8765/?job=job_f2a8f02a58c54b14`

## 验收中修复的框架问题

1. 终态摘要此前读取自进化早期 shadow decision，导致已进入生产的补丁仍显示未生效。现改为读取 apply/reload/runtime verify/rollback 之后的 record 终态。
2. 最终消息事实审查此前看不到生产验证语义。现保留确定性的 final settlement receipt，并让 final compose 直接消费该回执。
3. PDF 发送降级逻辑此前只读取 `render.semantic_output.path`，漏掉渲染 Event 顶层 `path`。现同时支持顶层 `path/pdf_path`。
4. CLI 未带显式 recipient ref 时会把 `cli-user` 当 QQ 用户。最终验收使用实例作用域内的真实收件人引用；错误队列被标记 superseded，未冒充成功。
5. `finish` 在必需终态发送节点明确失败时不再返回伪完成。

## 外部回归

监督硬化后执行了核心周期、消息、报告、交付、运行日志和 Core v1 测试，共 `189 passed`。相关模块通过 `py_compile`，`git diff --check` 通过。
