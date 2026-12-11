---
id: rsi_evolution_user_driven_report
title: 用户需求驱动的 docs/能力进化：验收报告
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, evolution, user-signals, docs, feature, report]
schema_ref: ""
max_chars: 16000
---

# 用户需求驱动的 docs/能力进化：验收报告

## 结论

“用户需求/偏好信号 → 变更路由 → docs 或 flow/feature 候选 → 质量/文档门禁 → 应用或拒绝”
的真实闭环已跑通，并完成过一次实际 docs 更新：

- 信号：带 `consent=improve` 的用户需求“文档里需要说明 canary 失败回执在哪里看，以及
  quality/stability 字段怎么读”；
- 路由：`docs`（medium risk，需审批）；
- 候选：模型只写 title/body，系统追加到目标文档并生成 unified diff；
- 门禁：隔离源码树中 `build_docs_catalog` + `check_docs` 通过；
- 应用：审批后写入公共文档并 commit `915f3f9`；
- 证据：`state/evolution/user_docs_loop/loop_20261211-133312/`（信号/提案/docs 回执），
  hash-linked 事件 `change/docs_proposed`、`change/docs_applied`。

过程中发现并修复：模型返回空正文时系统会写入占位内容 → 现在严格重试一次，仍无正文则
**rejected**，不应用。

## 能力清单

| 能力 | 模块 | 关键验证 |
|---|---|---|
| 受治理用户信号 | `user_signals.py` | consent/privacy/user_scope、hash-chain、脱敏、按 need_key 聚合 |
| 变更路由器 | `change_router.py` | knowledge/docs/skill/prompt/flow/code_patch/feature/config/ui + 风险/审批；测试最小工件、模型覆盖、非法回退 |
| docs 候选 | `docs_candidate.py` | 路径/隐私、隔离 build/check、docs freshness gate |
| docs 提案闭环 | `docs_proposal.py`、`tools/docs_evolve_once.py` | 模型只写正文、系统生成 diff、审批/应用/commit、hash-linked 事件 |
| feature 复合候选 | `feature_candidate.py` | code+docs 必需，flow/tests/ui/config 可选；隔离应用 + docs 检查 + pytest；frozen 拒绝 |
| 语义统计 canary | `flow_canary.py` | attempts>=2 需 ok-rate 100% + median 不慢；质量回退即使更快也拒绝 |
| 偏好运行时 | `preference_runtime.py` | 仅 personalize 同意；写入 turn contract 的 user_preferences/style hint，不改 flow/profile |
| 审批状态机 | `approval.py` | proposed→approved/rejected→applied→rolled_back，非法 transition 拒绝，hash-chain |
| 灰度/回滚 | `rollout.py` | cohort/percent flag、applied→rolled_back + flag 关闭 + rollback ledger |
| 自动 lab | `auto_lab.py` | evidence 必需、2/day、6h cooldown、apply_production=False |

## 复现命令

```bash
# 1) 记录带同意的用户需求
python tools/user_signal.py --workspace ~/partner_workspace record \
  --kind need --summary "文档里需要说明 canary 失败回执在哪里看" \
  --consent improve --need-key docs_canary_faq

# 2) 路由
python tools/change_route.py --workspace ~/partner_workspace

# 3) 生成/校验/应用 docs（公共 docs 需 --approve；--commit 写本地 commit）
python tools/docs_evolve_once.py --workspace ~/partner_workspace \
  --signal "文档里需要说明 canary 失败回执在哪里看" \
  --target docs/rsi/evolution/flow-canary.md --apply --approve --commit

# 4) 全量验证
bash scripts/ci.sh
```

## 剩余风险

1. **自动化程度**：auto-lab 触发器已就绪，但还未接入 daemon 定期扫描/真实失败事件；
   feature flag 也尚未接入运行时功能开关（目前是变更治理层）。
2. **feature 候选**：隔离 staging 与校验已实现，但还未跑一次真实“用户需求→feature 应用/拒绝”
   的完整生产闭环（docs 闭环已完成）。
3. **偏好驱动有限**：偏好目前只影响 turn contract 与消息表达提示；flow/默认工具选择尚未
   由偏好驱动（有意避免偏好绕过质量护栏）。
4. **公共 docs 审批**：当前是 operator `--approve`；更细的多用户/组织审批流未做。
5. **环境**：旧 git 无 worktree，已用 archive+patch fallback；隔离 canary/docs 仍是本地/真实模型，
   不进 GitHub CI。
6. **发布**：全部提交仍在本地，未 push；服务已重启运行新代码。

## 验证

- 全量 CI：694 passed；前端 7；benchmark fast 12/12；docs 43；architecture OK；
- 版本 1.3.30（本报告提交后 1.3.31）；`prepush_check` OK；未 push。
