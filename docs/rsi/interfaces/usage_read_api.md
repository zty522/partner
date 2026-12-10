---
id: rsi_interface_usage_api
title: 使用档案只读接口（RSI）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, usage, read-api, privacy]
schema_ref: ""
max_chars: 40000
---

# 使用档案只读接口

面向自进化（daemon/lab）与治理审计，**只读、脱敏、带预算与回执**。

| 方法 | 输入 | 返回 |
|---|---|---|
| `recent_conversations(window)` | 时间窗口/条数上限 | 对话摘要、conversation_id、信号计数 |
| `conversation(conversation_id)` | id | 脱敏消息序列 + 关联 job_ids |
| `usage_signals(since_seq)` | seq | 信号列表（类型/证据引用/时间） |
| `search_usage(query)` | 关键词/类型 | 命中片段 + 引用 + seq |

约束：

- 单次读取有字符/条数预算，超出截断并记录；
- 返回前脱敏（密钥/凭据/第三方标识/私有绝对路径）；
- 每次读取写 ReadReceipt（谁读、读了多少、为什么）；
- 默认不可写；删除/裁剪由治理维护任务执行。
