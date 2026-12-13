---
id: rsi_interface_web_conversations_and_font
title: Web 最近对话分页与可调字号
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, web, conversations, pagination, font]
schema_ref: ""
max_chars: 9000
---

# Web 最近对话分页与可调字号

## 最近对话：不设总数上限，按页加载

- `GET /api/conversations?offset=&limit=` 返回
  `{conversations, total, offset, limit, has_more}`；`limit` 单页 1-200；
- 服务端按 `updated_at` 倒序分页，`total` 是全部对话数，不截断；
- 前端首屏加载 50 条，侧栏滚动到接近底部时自动加载下一页，并提供“加载更多”兜底；
- 刷新/发消息后只刷新第一页；已加载的旧页保留，按 conversation_id 去重合并；
- 侧栏计数显示 `total`，不是当前已加载条数；
- 内存控制靠**分页大小 + 增量追加**，不一次性把全部对话正文载入内存。

`conversation_page()` 先流式读取每个会话的摘要（标题/时间/最后一条用户消息），
排序后只返回一页；`list_conversations()` 保留为兼容包装。

## 进化控制台

- 指令提交现在会真正启动 `self_improvement_cycle` Job（含 autonomous evolution），
  不再只写 `instructions.jsonl`；
- `run_now` 会优先提交最近一条未处理指令；
- 控制台以自然语言概览开头，长指令折叠、列表限高滚动，降低信息噪音。

## 字体与字号

- 文本字体栈与 DeepSeek Harness 一致：
  `-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB",
  "Microsoft YaHei", "Helvetica Neue", Helvetica, Arial, sans-serif`；
- 代码字体使用 DSH 的 code stack（SF Mono / JetBrains Mono / Fira Code / Consolas…）；
- 默认内容字号 **16px**（比旧的 14px 大两号）；可调范围 **10-22px**，与 DSH 一致；
- 顶栏 `A− / 数字 / A+` 控件调整全局字号，保存到浏览器 localStorage；
  CSS 通过 `--font-scale` 统一缩放所有显式 px 字号，不改变布局结构。
