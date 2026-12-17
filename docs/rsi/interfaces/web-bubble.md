---
id: rsi_interface_web_bubble
title: Web 工作气泡投影与展示顺序
tier: L2
authority: canonical
updated_at: 2026-12-17
owner: partner
tags: [rsi, web, bubble, projection, ui]
schema_ref: ""
max_chars: 9000
---

# Web 工作气泡投影与展示顺序

## 文本来源优先级

一个已完成 Job 的气泡正文按以下顺序取：

1. Job `metadata.turn_reply`（direct answer）；
2. 真实 `delivery.send_text` 事件（先 session log，缺失时回退 legacy run log）；
3. 人类可读 summary markdown（`report_markdown` 优先，拒绝 `{...}`/`<tool_exec>` 机器产物）；
4. 最后才用 artifact/run log fallback。

2026-12-11 修复：session log 只有 lifecycle 事件时，旧实现会跳过 legacy delivery 事件，
落到含 JSON 的 artifact summary，导致气泡显示 sources/claims JSON。现在 `delivery_text`
会回退 legacy run log；artifact summary 优先 markdown 并拒绝机器 JSON/tool trace。

## 展示顺序（2026-12-17 统一收束 + 二级收束）

- 所有助手气泡同一套格式：**气泡头（状态/流程标签/状态/标题/耗时/事件数/模型/caret）→ 待审批卡（始终可见，收束区外）→
  过程收束区 → 回复正文 → 非 CUA 图片（附件/产物）→ 交付产物 → 错误/重试**。
- **一级收束（气泡）**：`work-head` 控制过程收束区。已结束（done/error/cancelled）默认收束；运行中默认展开；
  用户手动点击后，本实例内状态变化不再覆盖（`manualTraceRef`）；未手动操作时 `running → done` 自动收束。
  收束时只显示气泡头 + 审批卡 + 正文 + 非 CUA 图片 + 产物 + 错误/重试。
- 过程收束区内容与顺序：**CUA 操作记录（`操作记录 · N 条动作`）→ 过程轨迹（`过程轨迹 · M 步`）→ 审计事件**
  （`details`，默认收束，位于底部）。`computer_use` 与 `iteration`/`guard` 共用该结构；`direct` 不显示收束头/过程区。
- **二级收束（每一步，默认收束）**：
  - 普通迭代/研究 step：`flow-step-head`（状态点、label、状态、时间、一行摘要、caret）→ 展开「具体执行」：`detail` 全文
    （pre-wrap、可滚动、不截断）、错误、`event_id`、类型/状态/时间；`step.cua` 时展示该动作详情/截图。
  - CUA 动作：`cua-action-head`（状态、`应用 · 动作`、耗时、一行结果摘要、caret）→ 展开「具体执行」：可读键值参数
    （`params_summary`，空则「（无参数）」）、`result` 全文、`error`、审批决策/理由/操作人、截图缩略图（点击 `onOpenImage` →
    ImageViewer）、动作 ID/耗时。待审批动作不在动作行里重复允许/拒绝按钮。
  - 展开状态按 `step.event_id || step-<index>` 与 `action.action_id` 记录在 `Set` 中；2s 轮询保持已展开项，新增项默认收束；
    气泡收起再展开也保留二级展开状态。
- **待审批例外**：`CuaApprovalCard`（`电脑操作待审批`、倒计时、理由输入、允许/拒绝）渲染在收束区外，始终可见可操作；
  `等待审批后继续操作电脑。` 提示在 running + pending 时保留。
- **截图归属**：CUA 截图（`source === "cua"`）不再进入 body 的 `bubble-image-grid`；仅展开对应动作后显示缩略图并可点开查看。
  附件/产物图片仍在 body 网格。
- 选择器保留：`data-flow`、`data-bubble-id`、`data-status`、`bubble-partner`、`work-card`、`work-head`、`work-trace`、
  `flow-step`、`cua-trace`、`cua-action-row`、`bubble-image-grid`。
- 测试映射：`src/test/WorkBubble.test.tsx`（一级/二级收束、运行/完成、待审批、轮询保持、截图归属、CUA 步骤、自定义参数）、
  `unifiedBubble.test.tsx`（MessageRow 待审批/图片/产物）、`CuaActivity.test.tsx`（动作二级收束/审计事件）、
  `bubbleMedia.test.tsx`（applyLiveCua/ImageViewer）。

## 历史损坏气泡的显示修复

对于旧版本已经落盘、正文是机器 JSON 的 finalized work bubble，`get_conversation` 在
**读取投影**时用当前可靠 delivery 文本修复显示，并在 `extra.projection_repaired=true`
标记；存储仍保持 append-only，不重写历史文件。

## 限制

- 只修复 finalized work bubble 的机器 JSON 文本；
- 真正的旧 Job 若没有可靠 delivery 文本，仍会落到 artifact summary。
