# LLM / Agent 接手阅读顺序

## 必读

1. 根目录 `AGENTS.md`。
2. `docs/sprints/sprint_36_纯Event生产迁移与三端重构.md` 与 ADR 0097，确认旧 Harness 退役、薄 Event Runtime 和三端重建目标。
3. `docs/architecture/event_flow_runtime.md`，确认 Event/Flow/Queue/Watchdog 边界；其“当前迁移边界”是实施起点，不是最终架构。
4. `docs/audits/system_convergence_audit_20260910.md`，理解本次单向迁移的根因。
5. `docs/README.md`。
6. `docs/current_status.md`。
7. `docs/reference/product_principles.md`，确认不可因新优化回退的产品基本原则。
8. `docs/architecture/manual_stable_core.md`，只读取手动消息体验中仍有效的产品行为，不继承旧 Harness 实现方式。
9. `docs/catalog.yaml`，根据当前实例和任务选择 L2/L3 内容。
10. 涉及系统自进化 / 监督 / 期望核对：`docs/expectations/system_quality.md` →
    `docs/architecture/event_interface_spec.md` →
    `docs/architecture/supervision_driven_evolution.md` →
    `docs/decisions/0113-supervision-driven-evolution-engine-loop.md`。

## 按任务选读

- 01/小红书：`docs/playbooks/xiaohongshu_browser.md`。
- 02/分子研究：`docs/projects/molecular_generation.md`。
- 手动消息、逐步回执和五实例轮换：`docs/architecture/manual_stable_core.md`。
- 项目续跑、主动学习、自进化：截至 2026-09-10 因系统收敛审计而冻结。恢复前只允许离线 fixture、迁移和单实例
  golden trace；不得直接重启五实例原生长跑。Campaign 仅可用于明确的离线 benchmark，不拥有生产 continuation。
- 外部资料/RL 借鉴：`docs/active_learning/external_learning_status.md`；涉及 Harness、事件证据或 trace 时再读
  `docs/architecture/harness_reference_adoption.md`。
- 上下文/文档库：`docs/architecture/knowledge_system.md`。
- 实例切换：`docs/architecture/instance_scheduler.md`。
- 连续数小时/整夜运行：`docs/architecture/continuous_campaign.md`、
  `docs/architecture/autonomous_scheduler.md`、`docs/architecture/recovery_and_watchdog.md`、
  `docs/architecture/cost_and_safety_budget.md` 和 `docs/operations/overnight_run.md`。
- 诊断 2026-08-23 两小时失败样本：`docs/operations/campaign_2h_audit_2026-08-23.md`。
- Sprint 11–13 是历史实验记录，不是当前启动说明。

## 历史文档规则

Sprint、`change_log.md` 和 `evolution_journal.md` 仅用于追溯。不得从历史记录推断当前实例活性或当前能力。
需要历史经验时，先通过目录/标签缩小范围，再读取对应片段，不整库注入。
