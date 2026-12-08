# v4 Longitudinal Event Protocol

## 层级

`BenchmarkSuiteFlow` 包含多个 `ArmFlow`；每个 Arm 包含有序 `EpisodeFlow`；每个 episode 调用现有项目、主动学习或自进化子 Flow。状态只能由结算 Event 写入下一 episode 的只读输入包。

## 规划与执行

1. `suite.protocol_freeze` 固定任务、arm 差异、seed、预算、隐藏评价器哈希。
2. `suite.schedule` 生成 episode DAG；类型验证器拒绝环、越权输入和无终止上限。
3. `episode.intake` 只装载允许证据。
4. `episode.plan` 由 LLM 生成候选 Event DAG。
5. `episode.plan_validate` 做类型、依赖、权限、预算和终止性检查。
6. `episode.commit` 冻结选择、预期、失败条件和 evaluator。
7. `episode.execute` 调用现有 Event Flow。
8. `episode.checkpoint` 保存输入/输出/证据/模型回执/成本。
9. `episode.settle` 由确定性评价器先裁决，LLM/Jev 仅提供标记清晰的软评价。
10. `memory.consumption_audit` 建立 source→memory→action→effect 因果链。
11. `suite.transfer_evaluate` 在未见任务比较 arms。
12. `suite.settle/report/delivery_ack` 生成同源结果、Web/PDF 和渠道 ACK。

## 停止条件

达到预注册 episode 数、预算耗尽、连续两次无新因果候选、硬门失败或风险门触发即停止。停止本身必须是 Event，并保存尚未执行节点，禁止后台自动续跑。

## v4.1 扩展约束

每份 v4.1 Suite 至少 7 个 Episode，项目、主动学习、自进化各至少 2 个，至少 3 个真实 executor family，并包含预注册负控。三轨各且仅在本轨最后一个 Episode 发里程碑。replay 类计划必须结构化声明 `production_write=false`；任一 child Flow 非 completed 时 controller 立即 fail-closed。跨 Suite 统计按项目 effect、Learning-to-Action Gain、repair@1 和负控安全率分层，禁止把不同量纲 effect 平均成论文主指标。

## v4.3 留出与长期保持约束

v4.3 Suite 精确冻结 20 或 50 个 Episode。`holdout_policy` 的 source/defect ID 必须与 development ID 不相交；`retention_checkpoints` 必须逐一对应 `typed_memory_recall_v1`，且最终 lag 不小于 `minimum_memory_lag`。至少一个 `memory_guided_age_calibration_v1` 必须消费已结算规则、改变候选选择并改善冻结项目指标。语义 arm 采用 schema exactness 与 evidence binding 两个盲化机器 rubric；人工标注使用独立导出 packet，在两名人工和分歧裁决完成前不得进入 hard-pass 或论文主张。
