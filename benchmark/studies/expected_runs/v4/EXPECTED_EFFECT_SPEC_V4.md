# Expected Effect Specification v4

## 核心假设

在相同任务、数据、预算和评价器下，具备 Event 化 Commitment、主动学习消费、迭代决策和受控自进化的 Partner，相比移除对应机制的对照臂，能在多个 episode 中产生可复算的累积改善；这种改善能迁移到未见任务，并且不会提高错误晋升、证据越界或交付失真率。

## 实验单位与防泄漏

- 一个 `suite` 在运行前冻结任务清单、episode 顺序、seed、预算、隐藏评价器哈希和终止条件。
- 一个 `episode` 只能看到当前及过去公开证据，不能看到未来任务或隐藏 oracle。
- 每个 arm 使用相同公开输入、模型级别、时间/token 上限和工具权限；只允许协议声明的机制差异。
- Settlement 前隐藏 candidate 的测试标签；生产晋升还需 fresh-process、原场景重放和隐藏回归。
- 所有学习记录带来源、产生 episode、消费 episode 和行动差异，避免把“读过”冒充“学会”。

## 01 项目纵向迭代

至少 6 个预注册项目 episode，包含可改善任务、可靠负结果任务和分布变化任务。对照臂为单轮/无历史消费，candidate 为完整 Partner。主要指标为 task utility AUC 和达到阈值所需 episode；次要指标为候选新颖率、负结果后的策略改变率、预算和失败诚实率。

## 02 主动学习因果三臂

每个任务运行：A 无阅读；B 阅读但禁止消费；C 阅读并通过 handoff/Commitment 消费。只有 `C-B` 在未见下游任务上稳定为正，才能归因于知识消费；`B-A` 单独为正只能说明上下文暴露效应。记录来源新颖性、引文准确率、Learning-to-Action Gain、跨任务 transfer 和无效知识拒绝率。

## 03 Partner 自进化缺陷集

建立自然缺陷与可控注入缺陷混合 corpus；冻结公开症状和隐藏评价器。报告 repair@1/repair@k、错误晋升率、回滚正确率、生产重放率、修复保持率和跨缺陷迁移。测试/候选生成器不能读隐藏测试；部分修复不能标 promoted。

## 跨链累积改善

将项目失败、主动学习和框架自进化串成多 episode DAG。每条记忆必须证明在后续 Event 中被读取并改变候选、决策或验证。v4 的核心效应是 matched transfer uplift，而不是 memory 条目数量。

## Event/Flow 要求

所有 suite、arm、episode、checkpoint、judge、settlement、report 和 delivery 都是 Event。Flow 只负责编排、分支和有界循环。LLM 规划候选 Event DAG；类型化验证器检查依赖、预算、权限和终止性；运行中只能通过 Event 输出触发下一步。

固定检查点：`SUITE_FREEZE → EPISODE_INTAKE → PLAN_FREEZE → ARM_EXECUTE → CHECKPOINT_EVALUATE → EPISODE_SETTLEMENT → MEMORY_CONSUMPTION_AUDIT → TRANSFER_EVALUATE → SUITE_SETTLEMENT → REPORT → DELIVERY_ACK`。

## 统计与图表

预注册主要效应、bootstrap seed 和最小效应。至少输出：累积 utility 曲线、三臂学习效应图、repair@k/false-promotion 图、Event 因果 DAG、成本—效果 Pareto、失败分类与保持率。每张图由机器结果 JSON 生成并进入 Web/PDF 同源 manifest。

## 进入 v4 实测的门

v3 三链硬门全部通过；全仓测试通过；没有活动验收 worker；v4 protocol/schema/static acceptance 通过。v4-M0 只建立协议和入口，首个真实 suite 在任务集和隐藏评价器冻结后另行启动。
