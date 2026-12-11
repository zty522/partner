---
id: rsi_interface_semantic_routing
title: 语义 flow 路由（入口决策）
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, routing, flow, entry-decision, quality]
schema_ref: ""
max_chars: 12000
---

# 语义 flow 路由（入口决策）

## 问题

提交时的确定性分类器只能作为先验：它用关键词/profile 预选 flow。纯关键词决定 flow
会误判新说法、隐含需求，并可能把需要质量/深度的任务送进快速档。

## 设计（2026-12-11）

- 服务端仍按确定性先验**预创建** flow（保证提交即时、可审计）；
- executor 的**唯一一次 entry-decision 模型调用**在 prompt 中看到：
  - 最近对话、用户消息；
  - 工作区可见条目（顶层文件/目录，限定数量）；
  - flow 候选项与选择规则：`quick_action` / `research_brief` / `project_iteration`；
- 模型输出 `flow` 建议；`normalize_entry_flow()` 做安全护栏：
  - research/质量要求高 → 不允许 quick_action；
  - `research_brief` 要求 `local_evidence_research()` 为真（研究意图 + 本地证据 + 无外部检索）；
  - 其他情况默认 project_iteration；
- 若模型建议与预创建 flow 不同，worker 在 flow 尚未执行任何节点前**切换 flow**：
  旧 flow 标记 cancelled，新 flow 从同一 root event 启动，job 保持同一身份；
  `metadata.entry_flow_switch` 记录 from/to/flow_id，task graph 重新 seed。

## 不变式

- 仍只有一次 entry-decision 模型调用；不新增提交/执行模型调用。
- direct_answer 不启动 flow。
- 规则仍是先验与安全兜底，不是最终裁决；模型建议不能突破护栏。
- 切换后 flow 的 plan/profile/contract 在切换之后写入。

## 测试

- `tests/test_entry_decision.py`：flow 解析、护栏（research 不能 quick、无本地证据不能
  research_brief）、真实 worker 切换 flow（旧 flow cancelled，新 flow 同 root event）。
