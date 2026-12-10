---
id: rsi_gates
title: 晋升门禁清单
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, gates, benchmark, safety]
schema_ref: ""
max_chars: 40000
---

# 晋升门禁

- **证据存在性**：引用的测试/回执/artifact 必须存在且 hash 可校验。
- **确定性比较**：baseline vs candidate 用同一冻结测试/任务集，禁止模型自评替代。
- **一致性**：CREAM 类规则（指标近等、证据矛盾、历史冲突 → 降级 inconclusive）。
- **benchmark 门禁（G7）**：生产应用前跑 `benchmark --fast` 预检（失败则拒绝 apply），
  apply 后再跑一次候选 benchmark；任一失败自动 `git revert`（`production_effective=false`）；
  回执写 preflight/candidate 的 summary、task_ids、report 路径；
- **outcome**：生产应用后由 detached collector 跑 benchmark fast suite，把 scorecard 写回
  `apply.json`（不依赖重启服务/通用 turn）；operator 断言只能作辅助。
- **安全**：外部内容许可/安全扫描通过；高风险写需审批；沙箱/权限档位满足。
- **回滚**：应用前记录 pre-commit/backup；失败自动回滚并写事件。
- **可观测**：整个决策过程可被进化控制台与审计回读。

任一门禁未过 → promoted 不得置 true；允许 inconclusive 并保留候选。
