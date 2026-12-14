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

## 对话标题与侧栏

- 新对话根据首条用户消息提炼主题；只接受模型最终输出中合规的短标题，失败时从用户原话提取主题。用户手动命名优先。
- 侧栏标题使用常规字重，显示最近消息的本地时间（今天、昨天或日期）。普通任务或关联的自进化任务未结束时，标题前显示活动标志；
- 点击铅笔可以重命名；主界面和标签页图标、顶栏品牌标志以及界面强调色随字号控件旁的预设主题一起切换。
- 对话页标题栏不再显示“单入口/自动路由/留痕”等副标题；
- 空白主页只保留品牌图标与两句产品说明，不再展示功能卡片和示例问题；
- 首条用户消息出现在聊天区顶部，新对话从上方开始向下排列。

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
- 顶栏 `进化 / 系统 / 新对话 / A− 数字 A+` 使用同一字体、字号与按钮高度；
- 自进化输入框为可换行多行文本（Enter 换行，按钮发送）；
- 气泡不再显示模型名，复制按钮旁也不显示；
- 轨迹只保留箭头收展，不再显示“轨迹/收起轨迹/内部事件”文字按钮；
- 轨迹与页面不会在新事件到达时自动滚到底部；
- 顶栏 `A− / 数字 / A+` 控件调整全局字号，保存到浏览器 localStorage；
  CSS 通过 `--font-scale` 统一缩放所有显式 px 字号，不改变布局结构。
