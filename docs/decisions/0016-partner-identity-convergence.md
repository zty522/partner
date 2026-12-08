# 0016 Partner 身份收敛与比较归因分项

日期：2026-09-17 · 状态：已实施

## 背景
`01`–`05` 被当作固定能力执行器（01=小红书、02=分子生成…），导致跨项目委派时"项目默认负责人"覆盖"明确指定的 Partner"，且自进化决策把"目标修复/新增回归/既有阻塞"混为单一布尔值。

## 决策
1. **身份收敛**：`01`–`05` 定义为独立 Partner 身份的兼容 ID，支持可读名称（`partner/identity/partners.py`）。项目归属与任务执行身份分离：`project_default_owner` 是建议，`executing_partner` 是明确指定身份，后者不可被前者覆盖。
2. **比较归因分项**：`matched_execution.compare` 输出六分项（improved / regression_passed / breakdown{target_fixed,target_regressed,new_regressions,existing_blockers}），`improved`（目标修复）与 `regression_passed`（无新增回归）为独立字段，`decision`（发布门）需两者同时满足。

## 动机
- 缺陷1：上轮"01 验收"实际 assigned=02（把验收项编号与实例编号混淆）；项目硬绑定放大混淆。
- 缺陷2：上轮决策把"目标已修复但引入回归"笼统归为 rejected，未区分目标改善与既有阻塞。

## 后果
- 新任务身份由 `resolve_partner` 唯一解析，后续不可漂移。
- 旧字段保留（兼容），不追溯改写历史执行身份。
- 回归测试：`benchmark/interaction/test_identity_no_reroute.py`（4 项）+ `benchmark/evolution/test_compare_attribution.py`（2 项）。
