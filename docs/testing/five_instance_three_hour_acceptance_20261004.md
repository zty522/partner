# Partner 01–05 三小时持续运行验收

日期：2026-10-04

## 共同运行契约

- 每个 Job 从 `cycle.initialize` 真正开始时计算 10,800 秒运行窗口。
- 不设置 `max_rounds`。每个项目轮由 LLM 根据真实 Settlement 设计下一轮 Event Flow。
- 当前假设完成不等于整项 Job 完成；剩余时间内必须选择新的未解决问题。
- 重复动作由确定性 fingerprint 守卫拒绝并重规划；连续低信息轮次转为新机制或可解决知识缺口的主动学习。
- 截止前预留 600 秒，停止创建新项目轮，完成 benchmark、报告、记忆及 Partner 机制审查。
- 每个任务同时投递 Web 与该实例 QQ，生成研究内容优先的网页记录和 PDF，并保留 Event 输入、输出和证据引用。
- 01–04 的 Partner 自进化只形成候选和审计结论，不应用生产修改；05 可在隔离 baseline/candidate 和回归通过后晋升一次。

## 五个互补任务

### 01：只读内容研究与证据质量

在 `xiaohongshu_operations` 中，基于已有本地材料和可访问公开资料，建立“高质量科研/AI 内容线索识别”流程。比较至少两种证据抽取或排序策略，形成可复算评分表、来源引用和一个可执行内容研究结论。禁止登录、发布、点赞、评论或修改外部账号。

覆盖：只读外部信息、来源核验、定性与定量混合评价、非重复长期迭代、双渠道交付。

### 02：分子生成与冻结 benchmark

在 `molecular_generation` 中使用 `/mnt/e/work/projects/OmpA` 与现有 DAVIS benchmark 数据，推进一个真实可度量的分子候选问题。项目轮需产生分子或数值产物、配对比较和拒绝/晋升证据；父 Flow 嵌入 `pk_target_feature_v1`，冻结数据、split、seed、baseline 与 `target_kmer32` candidate。

覆盖：科学项目推进、Commitment、baseline/candidate、确定性 benchmark、迭代和失败诚实性。

### 03：分子动力学证据再分析

在 `molecular_dynamics_study` 中只使用 `/mnt/e/work/projects/IL33` 已有轨迹、日志和分析产物，逐步回答“哪些现有证据能够稳健支持关键相互作用/稳定性结论”。每轮只推进一个可证伪问题，比较分析口径或时间窗口并生成数值表/图；不得启动预计超过剩余窗口的大型新模拟。

覆盖：大型本地项目读取、资源预算、工具失败恢复、图表证据、跨轮结算。

### 04：主动学习及下游消费

读取 `~/partner_workspace/external` 的本地资料，围绕 Event/Flow 自主系统如何减少无效重复提出新假设。每次学习必须记录来源、摘录边界和 handoff；后续项目轮必须用 matched comparison 证明学习是否改变计划或结果，不能把“读过”当成“改善”。想法写入独立研究产物。

覆盖：本地主动学习、来源约束、handoff、下游消费、知识未改善的诚实结算。

### 05：Partner 运行机制自进化

读取近期真实 Job、Event Flow、消息、报告和失败日志，寻找一个高频且可复现的 Partner 自身机制缺陷。冻结缺陷定义、baseline、candidate、评价程序和失败条件；只在隔离测试与相关回归通过后晋升一次，否则拒绝。项目指标不得冒充自进化指标。

覆盖：日志索引消费、Partner/项目边界、候选实验、回归、晋升/拒绝和生产证据。

## 验收视角

最终按每个 Job 检查：实际运行时长、项目轮数、不同动作 fingerprint 数、有效业务增量、主动学习触发原因及下游消费、自进化对象、benchmark Settlement、Web/QQ ACK、PDF/网页研究内容占比、失败与恢复记录。系统通过不等于五个研究假设都成功；假设被真实否证也属于有效进展。

## 本次真实运行

五个任务已通过统一普通消息入口提交，运行由 `project_cycle@3.1.0` 自身控制，没有 campaign/wrapper 代替实例决策。Job 与网页入口：

- 01：`job_ee289030656941ac` — `http://127.0.0.1:8765/jobs/job_ee289030656941ac`
- 02：`job_a192d33e710c4e82` — `http://127.0.0.1:8765/jobs/job_a192d33e710c4e82`
- 03：`job_9bdef69331f147c0` — `http://127.0.0.1:8765/jobs/job_9bdef69331f147c0`
- 04：`job_969e5de2a2024163` — `http://127.0.0.1:8765/jobs/job_969e5de2a2024163`
- 05：`job_be5260ad99a64c23` — `http://127.0.0.1:8765/jobs/job_be5260ad99a64c23`

机器清单保存在 `partner_workspace/state/acceptance/five_instance_three_hour_20261004/run_manifest.json`。五个 `cycle_policy.json` 均已确认 `continuation_mode=until_deadline`、`run_duration_seconds=10800`、`max_rounds=null`。
