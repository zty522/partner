---
id: rsi_evolution_flow_evolution
title: 受控 flow 自进化（flow 候选 / 校验 / 应用 / 回滚）
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, evolution, flow, governance, candidate, rollback]
schema_ref: ""
max_chars: 16000
---

# 受控 flow 自进化

Event Flow 定义（`partner/event_flows/definitions/*.json`）是运行时权威数据。自进化可以在
**受控候选**流程里提出/验证/应用新版本，而不是直接改运行时。

## 治理变化（1.3.6）

`tools/export_flow_definitions.py --check` 现在校验提交的 JSON（schema、index 一致性、
依赖/环、可加载性），**不再要求 Python builder 与 JSON 相等**。builder 仅作为历史 authoring
工具；这样纯数据的 flow 变更（含自进化候选）才能通过 CI。

## 生命周期

1. **propose**：候选包含 `artifact_type="flow"`、`flow_document`（完整新版本 JSON）、
   `target_files`（definitions 文件 + index）。
2. **validate**（`partner/event_flows/governed.py`）：
   - schema 校验（`partner/spec/schemas/flow.schema.json`）；
   - 已存在 flow 必须版本单调递增；
   - node_id 唯一、依赖存在、无环、可达；
   - 每个 `event_type` 已在 event catalog 注册；
   - 必须包含 `delivery.send_text`/`send_pdf`，避免候选产出无用户交付。
3. **stage**：在隔离目录写定义 + index 预览 + `receipt.json`（document sha256、base version、
   touched files）。
4. **compare**（deterministic）：候选校验通过 + 现有定义仍可加载 = improved/regression_passed；
   证据为校验/隔离回执，无模型裁决。晋升还需行为 canary 报告（见下）。
   lab 可在 isolate 阶段自动跑 canary（`intent_contract.flow_canary_execute` / `run_flow_canary`），
   promotion 直接读 `isolate.flow_canary`，无需 operator 提供。
5. **apply**（显式生产应用）：写 JSON + index → 刷新 `scripts/frozen_contracts.json` →
   git commit → 跑 flow check + benchmark fast；任一失败自动 revert。
6. **rollback**：git revert 该提交，index/flow 定义回到应用前。

## 日志与审计

- 演化账本（hash-linked）：`flow/candidate_validated`、`flow/applied`、`flow/rolled_back`，
  payload 含 flow name/version/base_version/sha256/applied/rolled_back/reason；
- 候选注册（`execution_contract.kind=flow`）记录 flow_experiment、flow_sha256、validation_sha256；
- 生产应用回执 `state/evolution/applied/<candidate>/apply.json` 记录 validation、frozen refresh、
  benchmark preflight/candidate、flow check、applied_commit、rollback；
- Job 侧仍按 `definition_version` pin flow；事件目录快照与 run log 保留。

## 多操作候选（1.3.13）

flow 提案不再局限于“删一个节点”：`propose_flow_with_operations()` 支持一次候选内
增删节点、改依赖、改 parameters/event_type/continue_on_failure，统一版本递增并先做
schema/图/事件/交付节点校验，再交给 canary。CLI：
`python tools/flow_evolve_once.py --flow <name> --operations ops.json --apply`。
候选仍必须通过全部 canary 场景（质量优先），否则拒绝/不应用。

## 模型生成多节点候选（1.3.17）

`flow_designer.py` 让模型基于 run log/benchmark/usage/knowledge 证据生成 1–N 个多节点
flow 候选（增删节点/依赖/参数/event_type/continue_on_failure）；prompt 内置硬约束
（保留交付路径、不改 evaluator、不为速度删质量节点），每个候选独立走 schema 校验，
非法候选被拒不影响合法候选。CLI：
`tools/flow_evolve_once.py --flow <name> --design [--design-count N]`。

## flow + handler 复合候选（1.3.19）

新增 flow 节点如果依赖 handler 代码变化，必须作为复合候选一起校验：
`flow_code.py` 先做 flow/schema 校验、code patch 路径/冻结层检查，并要求补丁引用
flow 使用的事件类型；通过后在隔离 git worktree 中同时应用代码补丁与 flow 候选跑 canary，
结束删除 worktree。纯 flow 候选不能绕过 handler 实现缺失的问题。

## 防 reward-hacking 与预算（1.3.22）

- `freeze_boundary.yaml` 现在真正生效（修了路径 bug），并把行为评测器
  `flow_canary.py`/`flow_search.py`/`flow_code.py` 与 `benchmark/flow_canary/**`
  冻结，自进化候选不能改自己的测试；
- 拒绝/不通过的 flow 候选写入 negative knowledge，后续搜索直接跳过；
- 每次搜索最多 4 个候选、3 个 attempt；canary receipt 记录 median/ok-rate 稳定性指标。

## 多候选搜索（1.3.18）

`flow_search.py` 对 N 个候选逐个跑 canary（共享一次 baseline，失败 baseline 自动重试），
按“promoted → 质量分 → 提速 → 绝对耗时”排序；只选择 promoted 候选，否则全部拒绝。
`tools/flow_search_once.py --flow ... --design-count N [--apply]` 走模型生成→搜索→可选应用；
每个候选/搜索结果写 hash-linked 证据（`flow/candidates_searched`）。

## lab e2e（1.3.21）

显式 flow 候选在 self_evolution lab 中直接使用（不再让模型另造候选）；isolate 自动 canary
的结果作为 matched_compare 的机器证据（拒绝/不通过即 reject），并进入 promotion 决策的
`criteria.flow_canary`。隔离节点内 canary 需要更长事件超时（lab 进程
`PARTNER_OLLAMA_DEEP_TIMEOUT_SEC=900`）。

## 晋升行为门禁（1.3.9）

`promotion_decide` 对 `artifact_type=flow` 增加 fail-closed 检查：必须提供
`canary_report`（或 intent_contract.flow_canary），且 `decision=promoted`；
缺失或未通过 → 降级 inconclusive，并写 `criteria.flow_canary`。结构校验不再是
晋升的充分条件。

## 行为 canary（1.3.7）

flow 候选在应用前必须通过 repo 内场景 canary：`PARTNER_FLOWS_DIR` 隔离安装候选定义，
临时 partner 跑固定 workspace/prompt，baseline 与 candidate 对比状态、产物与关键消息；
不通过/更慢则拒绝，详见 `evolution/flow-canary.md`。

## 限制（下一步）

canary 目前单次运行、场景只覆盖 research_brief，且对模型波动敏感；下一步做多 attempt/中位数、
更多场景与 held-out 质量断言。
