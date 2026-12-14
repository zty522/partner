---
id: rsi_gates
title: 晋升门禁清单
tier: L2
authority: canonical
updated_at: 2026-12-14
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

## 可对账机制（2026-12-14）

- **用户可见功能的行为验收**：候选设计必须给出冻结的 `feature_acceptance`
  （行为/交互级 Vitest 测试与检查清单）。`feature_verified=true` 仅当 baseline 未通过、
  candidate 通过且 regression/既有期望均满足；仅构建通过或既有测试通过不得置
  `feature_verified` / `improved`。没有行为验收的旧候选不按功能晋升。
- **结构化 outcome 合同**：`outcome_contract` 固定 `metric / predicted / criterion /
  actual / artifact{path,sha256}`；门禁从声明的 artifact 读取实际值、校验 sha256 与数值
  判据（区间/阈值/方向）。文件名不再作为 outcome 证据；缺合同、缺字段、哈希或数值不符
  一律 inconclusive。
- **异源独立审查**：审查记录 `reviewer_source`。确定性规则审查（`rule_set` 标明版本）
  与模型生成异源；同源模型审查只能作辅助信号，不能单独支撑 promotion。缺少异源审查
  证据不得 promoted。
- **真实对照重放与 held-out 指标**：baseline/candidate 在同一冻结任务、同一预算下分别
  真实执行；隔离 manifest 固化一组未参与候选生成的 held-out 场景。comparison 必须写出
  baseline/candidate 的 `metrics`（含 held-out 通过数/通过率）；缺对照、未跑 held-out 或
  candidate held-out 退化不得 promoted。
- **账本外部锚**：事件链尾 hash 追加写入工作区之外的可配置锚点目录
  （`PARTNER_EVOLUTION_ANCHOR_DIR`，默认 `/var/tmp/partner_evolution_anchors`）。
  `verify_chain()` 同时校验哈希链与最新外部锚，历史行修改或整链重算都能被发现；锚写失败
  写入 `state/evolution/ledger_anchor_failures.jsonl` 并告警，不静默吞掉。
- **字段接线检查**：`scripts/check_field_wiring.py` 在 CI 中检查合同字段至少有一个非
  docstring 的代码引用；已删除的字段（如 `layered_rules`）不得只以文档形式回归。
- **真实回放**：`scripts/evolution/replay_code_copy_feature.py` 对历史候选执行 baseline/
  candidate 行为验收、held-out、outcome 合同、异源审查、账本验证，并把证据写入
  `state/evolution/replays/`，进化控制台历史区显示“可复现回放”。
