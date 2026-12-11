---
id: rsi_interface_quick_action
title: quick_action 有界快速档与防泛化护栏
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, flow, quick-action, routing, latency, guard]
schema_ref: ""
max_chars: 12000
---

# quick_action 有界快速档与防泛化护栏

`quick_action` 是单次有界本地操作的短 flow（8 节点：understand → inspect → plan →
execute → verify → compose → send → delivery_verify）。它不是通用加速线路。

## 选择条件（两层）

1. 确定性分类器 `classify_request` 返回 `profile=quick`：只对本地动作词 + 工作区上下文
   （读/写/修复本地文件、列表、跑测试等）成立；research 词优先返回 deep。
2. service 选择 flow 时再加护栏：`profile=quick` 且 `intent_contract.research_intent`
   为空才走 quick_action；研究意图即使 profile 被误标 quick，也回到 project_iteration。

因此调研/综述/论文/最新进展、项目迭代、修复+部署等任务不会走 quick_action。
研究任务中“证据已在工作区”的情况走 `research_brief`，外部研究走 `project_iteration`。

## 证据

- A/B canary（2026-12-11，`quick_action_listing`）：quick_action 66.89s vs
  project_iteration 132.07s（同场景双方通过）→ 保留 quick_action；
- quick_action 配置修改场景 baseline 41.69s 通过；
- 路由护栏测试 `tests/test_quick_routing_guard.py`：research/project 提示必须 deep，
  本地有界操作必须 quick，且 service 层禁止 research_intent 进入 quick_action。

## 风险

quick_action 是“少做节点”的快速档；如果它被错误用于复杂请求，verify 可能只看到浅层证据。
当前依靠确定性分类 + research_intent 护栏 + canary A/B 控制；若未来出现快速档误用，
应由 A/B/场景门禁发现，再评估收窄或删除。
