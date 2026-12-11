---
id: rsi_evolution_rollout_auto_lab
title: Feature flag/cohort 灰度、回滚演练与自动 lab
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, evolution, rollout, rollback, auto-lab]
schema_ref: ""
max_chars: 9000
---

# Feature flag/cohort 灰度、回滚演练与自动 lab

## 灰度

`rollout.py` 在工作区保存 `state/evolution/feature_flags.json`：

- `set_flag(flag, enabled, cohort, rollout_percent, artifact_id)`；
- `is_enabled(flag, cohort)`：cohort 不匹配直接 false；百分比按
  `sha256(flag:cohort)` 桶确定性放量；
- 高风险 feature/docs 可以按 cohort/percent 逐步启用，出问题可 `disable_flag`。

## 回滚演练

`rollback_feature(artifact_id, flag, reason)`：

1. 要求审批账本中 artifact 处于 `applied`；
2. 禁用关联 flag；
3. 审批状态机 applied → rolled_back；
4. 写 `state/evolution/rollbacks.jsonl`（artifact/flag/审批/reason）。

非法状态（未 applied）拒绝回滚。测试覆盖“批准→应用→回滚”和 flag 关闭。

## 自动 lab

`auto_lab.py` 由真实失败/需求触发既有 self-evolution lab：

- 必须有 evidence refs；
- 预算：默认每天最多 2 次、冷却 6 小时；
- 触发后只启动 lab（isolate/canary/promotion），`apply_production=False`；
- 记录 runs/last_job_id/last_evidence 到 `state/evolution/auto_lab.json`；
- 生产启动脚本默认开启；`PARTNER_AUTO_LAB_RUNTIME=0` 可关闭；
- 后续 daemon 只负责“有证据时调用触发”，不会绕过 canary/审批。

## 与安全边界的关系

灰度/回滚不改变候选验证；自动 lab 也不能直接生产应用。高风险 feature 仍需要
审批状态机 + canary/质量门禁 + cohort 灰度，形成“可关闭的变更”。
