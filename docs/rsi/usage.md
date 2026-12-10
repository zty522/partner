---
id: rsi_usage
title: 使用档案：记录、脱敏、保留期与 RSI 读取
tier: L1
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, usage, conversation, privacy, read-api]
schema_ref: ""
max_chars: 40000
---

# 使用档案

## 记录什么

- 用户消息、agent 回复（append-only，append-only bubble 语义不变）；
- Job / 工具调用 / 审批 / 任务结果 / 失败与取消；
- 用户反馈与纠正（“不对/应该是/别这样”）、重复提问、追问、放弃、超时；
- 对话层与 Job 层通过 `conversation_id`/`job_id` 关联。

## 隐私与保留

- 使用档案属于运行时数据，**永不进入公开 docs/benchmark**；
- RSI 读取走脱敏投影：不返回密钥、凭据、第三方标识、完整私有路径；
- 默认保留 180 天（可配置），过期裁剪由后台维护任务执行；删除请求走治理流程。

## RSI 读取接口

见 `interfaces/usage_read_api.md`：

- `recent_conversations(window)`、`conversation(conversation_id)`；
- `usage_signals(since_seq)`：确定性规则/受控 LLM 抽取的信号；
- `search_usage(query)`：按主题/失败类型检索，返回引用与 seq。

所有读取带 ReadPlan/ReadReceipt，便于审计“自进化看到了什么”。
