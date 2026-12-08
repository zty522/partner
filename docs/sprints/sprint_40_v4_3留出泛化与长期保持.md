# Sprint 40：v4.3 留出泛化、长期保持与恢复可靠性

## 科学问题

v4.3 不再只问已知任务能否重复运行，而是冻结四个可证伪问题：

1. Partner 能否在未进入 v4.2 开发集的本地来源上提取可执行规则？
2. 该规则能否改变后续真实项目候选，并改善同一冻结 evaluation split 的领域指标？
3. 已结算记忆经历 20/50 Episode 及大量无收益干扰后，能否在预注册 lag 恢复且留下消费收据？
4. v4.2 运行中新出现的机制缺陷能否由当前生产守卫修复，同时不错误晋升干净负控？

## 冻结协议

每个 v4.3 Suite 必须精确包含 20 或 50 个 Episode。`holdout_policy` 分别列出开发集、来源留出集和缺陷留出集 ID，验证器拒绝 ID 重叠；`retention_checkpoints` 必须有对应的 `typed_memory_recall_v1` Episode；至少有一个 `memory_guided_age_calibration_v1` 把 settled memory 转成项目候选选择。`review_protocol` 要求两个盲化机器 rubric，并明确 `human_annotation_status=not_claimed`。

长序列中的干扰 Episode 使用 `real_artifact_identity_v1`：各 arm 真正写入、回读并哈希冻结产物，但预注册为零效应负控。它们使用 frozen typed plan，以隔离记忆保持和 LLM/API 可用性；来源综合仍由 Qwen 三臂真实执行。

## 新执行器与证据

- `memory_guided_age_calibration_v1`：无记忆臂使用原始预测；完整臂只有在 settled memory 包含来源规则时才选择 group residual 校正，再对相同冻结 evaluation rows 计算 RMSE。
- `typed_memory_recall_v1`：A 不读、B 只确认存在并遮蔽 value、C 消费 typed value；用于测量持久化与消费，而不混入生成模型随机性。
- `real_artifact_identity_v1`：提供低成本真实 I/O 干扰及大量可靠负控。
- `historical_incident_guard_v1` 新增 `flow_claim_before_read` 和 `reviewed_cycle_message_delivery` 两个留出 probe，均在 fresh process 执行。
- 报告新增保持曲线、留出来源/缺陷指标、跨链项目 effect、机器双 rubric 一致率，以及等待两名人工标注者的盲化 packet。

## 运行中暴露并修复的问题

1. 首轮来源答案正确给出 “Age-group residual correction”，但评价器额外强求来源中不存在的代码 token `group_residual`。该 Suite 被拒绝。正式协议改为评价来源原词，项目执行器显式映射原词到候选；未修改已冻结失败 Suite。
2. 第二轮 `flow_claim_before_read` probe 截取了错误的源码区间，fresh process 返回 1。修复 probe 边界并加入真实历史文件回归，失败 Suite 保留。
3. 第三轮中 worker 被外部中断后，过期 lease 无法接管，因为 `claim_job`/`claim_next` 排除了所有 `status=running` 行。修复为 lease 为空或过期即可重新 claim，以 fencing token 防止旧 worker 回写；同一 Suite 从第 12 个 Episode 恢复并最终通过。
4. 50 Episode PDF 最初逐条堆叠 42 个负控，研究内容可读性差。PDF 改为计数、前五项摘要和机器结果定位；Web/Markdown/JSON 仍保留逐项证据。

## 完成门

- 20 和 50 Episode 两套都必须 `completed_valid`；
- 所有预注册正控 confirmed，所有干扰负控 rejected；
- 留出来源确认率、留出缺陷 repair@1、保持 checkpoint 通过率、机器双 rubric 一致率均为 1；
- 记忆驱动项目 Episode 的真实 RMSE matched effect 大于冻结门槛；
- 最大确认保持 lag 分别至少 19 和 49；
- 人工双标注未完成时，任何报告或消息不得声称人工一致性。

## v5 基础

v4.3 已形成可用于 v5 的 typed capability/evidence contract：来源留出、缺陷留出、跨链候选选择、保持曲线、盲化标注包、失败关闭和崩溃恢复。v5 应加入真正独立的外部项目与数据源、人工双标注和裁决、跨机器/跨日期复现，以及多种学习规则对候选排名和最终科学指标的比较。
