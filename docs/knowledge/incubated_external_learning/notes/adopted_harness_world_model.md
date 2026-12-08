# Harness 与世界模型孵化结论：Partner 正式采用边界

**来源**：`partner_test/hermes_external_learning` 历史笔记、DeepSeek/Codex/OpenClaw/Hermes 本地源码审计  
**抓取时间**：2026-08-30 收敛迁移  
**主题**：agent framework / world model / continual learning / event sourcing

## 已采用

- 事件账本是事实主干，模型上下文和状态是可重建投影。
- Thread/Turn/Item 与 Partner 的 Project/Episode/WorkItem 分层对应；长期工作必须 checkpoint/recover。
- 工具调用经过统一权限、执行和后置验证管道，不能由 Candidate 绕过。
- 世界模型采用“观察—联想—多假设—主动求证—记忆巩固”；Transformer 只提出候选，独立统计评价负责裁判。
- 自进化用 Issue→Candidate→匹配实验→PolicyDecision；RL 仅用于可重复、可信奖励的行动选择。

## 未采用

- 不复制其他 Harness 的整体运行时或品牌接口。
- 不把外部笔记自动提升成 Skill。
- 不把固定函数核、训练准确率或模型自述当作通用认知能力。
- 不允许 `partner_test` 成为 Partner 的运行时依赖。

## 可执行落点

- `partner/cognition/world_model/`：Partner 自有假设、记忆、Transformer provider 和 shadow benchmark。
- `partner/governance/evolution_events.py`：Event-first 事实账本。
- `partner/governance/long_horizon_loop.py`：项目、学习、Candidate 与 WAIT 的长时域相位。
- `partner/v2/world_model_events.py`：冻结三领域 shadow/matched Event。
