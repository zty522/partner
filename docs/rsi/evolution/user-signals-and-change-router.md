---
id: rsi_evolution_user_signals_change_router
title: 用户信号与变更路由器
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, evolution, user-signals, routing, privacy]
schema_ref: ""
max_chars: 12000
---

# 用户信号与变更路由器

目标：Partner 在用户使用中按偏好/需求更新 docs、调整 flow、补 handler 或扩展 feature，
而不是只沉淀 skill；但每个信号都受同意、隐私和风险分层约束。

## 1. 受治理的用户信号

`partner/evolution/user_signals.py` 记录四类信号：

- `preference`：回答风格、格式、语言、交互默认值；
- `need`：用户想要但尚缺的能力/体验；
- `capability_gap`：反复失败、拒绝、人工纠正归纳出的能力缺口；
- `outcome_feedback`：对结果满意/不满意、修改意见。

每条记录有：

- `consent`：`none / improve / personalize / both`；
- `privacy`：`private / workspace / public_safe`；
- `user_scope`、`source`、`evidence_refs`、`metadata`；
- `prev_hash/hash` 链式审计。

只有 `consent_improve=True` 的信号进入变更提案；只有 `consent_personalize=True`
的信号进入个人化默认值。摘要会脱敏绝对私有路径/令牌；原始聊天不需要、也不默认保存。

聚合：`aggregate_needs(min_count)` 按 `metadata.need_key` 聚合，只有达到阈值才提案，
避免一个用户偏好直接改全局产品。

## 2. 变更路由器

`partner/evolution/change_router.py` 把信号映射到最小正确工件：

| artifact | 层 | 默认风险 | 示例 |
|---|---|---|---|
| knowledge | capability | low | 经验/方法/事实 |
| docs | docs | medium（需审批） | 接口/使用说明 |
| skill | product | low | 可复用步骤 |
| prompt | product | low | 回复风格/默认措辞 |
| flow | flows | medium（需审批） | 执行顺序/节点编排 |
| code_patch | capability | medium | 现有行为 bug |
| feature | product | high（需审批） | 新入口/集成/多工件功能 |
| config | kernel | medium | 阈值/开关 |
| ui | web | high（需审批） | 界面/交互 |

- 先启发式选择最小工件；可用模型精化（`model_assist`），但输出必须通过允许的
  artifact/layer/risk schema，否则回退启发式；
- 提案写入 `state/evolution/change_proposals.jsonl`，带 `prev_hash/hash`、证据、
  质量准则、回滚和 `requires_approval`；
- `route_pending()` 优先处理聚合后的需求，再处理单条同意信号。

## 3. CLI

```bash
python tools/user_signal.py --workspace ~/partner_workspace record \
  --kind capability_gap --summary "用户多次需要把报告导出为 docx" \
  --consent improve --need-key export_docx --user-scope u1
python tools/change_route.py --workspace ~/partner_workspace
```

示例结果（两个用户、同一 need_key）：路由为 `feature`（增加 docx 导出能力），
风险 high、需要审批；不会因为单个偏好直接修改公共 docs 或产品。

## 4. 与后续候选的关系

路由只产出 `ChangeProposal`，不直接改文件。后续：

- docs 提案 → `docs_candidate.validate_docs_patch()`（隔离构建/链接/隐私）；
- flow 提案 → flow designer/canary/search；
- feature 提案 → 多工件 feature 候选（handler/catalog/flow/docs/tests/UI flag），
  隔离验证、风险审批、灰度与回滚。
