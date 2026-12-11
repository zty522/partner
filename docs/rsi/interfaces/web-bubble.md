---
id: rsi_interface_web_bubble
title: Web 工作气泡投影与展示顺序
tier: L2
authority: canonical
updated_at: 2026-12-11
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

## 展示顺序

- 工作气泡内部：**轨迹链 → 回复正文 → 交付产物**；
- 轨迹链可折叠；折叠只影响轨迹块，不改变气泡宽度；
- 已完成历史默认折叠轨迹，运行中默认展开。

## 历史损坏气泡的显示修复

对于旧版本已经落盘、正文是机器 JSON 的 finalized work bubble，`get_conversation` 在
**读取投影**时用当前可靠 delivery 文本修复显示，并在 `extra.projection_repaired=true`
标记；存储仍保持 append-only，不重写历史文件。

## 限制

- 只修复 finalized work bubble 的机器 JSON 文本；
- 真正的旧 Job 若没有可靠 delivery 文本，仍会落到 artifact summary。
