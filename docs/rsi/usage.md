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
- `usage_signals(since_seq)`：确定性规则/受控 LLM 抽取的信号
  （correction / repeat_question / job_failed / abandoned_turn / follow_up /
  latency_complaint / slow_job），返回 `signals + summary`；
- `search_usage(query)`：按主题/失败类型检索，返回引用与 seq；
- `backlog(status, limit)`：查询证据强度排序的候选 backlog（见下）。

实现（G2）：`partner/usage/read_api.py::UsageReadAPI`，方法
`recent_conversations / conversation / usage_signals / search_usage / recent_jobs / job`。
所有返回先脱敏（密钥、绝对路径、邮箱、第三方标识），默认保留 180 天、单次行数/字符预算；
每次调用追加 `state/usage/read_receipts.jsonl`（subject/method/params_digest/returned/chars），
便于审计“自进化看到了什么”。Job 事件通过 `partner/session/runlog.py` 并入 v1 会话档案。

## 使用信号（G12）

实现：`partner/usage/signals.py`（无模型、确定性）。

- 规则抽取：纠正词、相邻重复问题（归一化包含/相等）、失败/阻塞/取消 Job、未答复轮次、
  追问句式（再/继续/接着/这个/刚才…）、时延投诉词、超 600s 的慢 Job；
- 每条信号：稳定 id、type、severity、conversation_id/job_id、redacted evidence（≤300 字）、source；
- **受控 LLM 抽取**可选：调用方注入 `llm_extractor(conversation)`，输出只接受白名单 type 与非空
  evidence，统一 redaction；异常/非法行被丢弃，规则结果不受影响；
- 样本回归：`tests/fixtures/usage/conversations.json` 固定样本断言各类型数量；
  Event 日志/读取回执均不含密钥/私钥/邮箱。

## 候选 backlog（G12）

实现：`partner/usage/backlog.py`。

- 信号按 type 聚合成候选（`candidate_id=usage_<type>`，title 固定），保留 evidence/source_refs；
- **优先级按证据强度**：`score = type_weight × frequency + severity_mean`
  （job_failed 5 > correction 4 > repeat/abandoned 3 > latency 2 > follow_up/slow 1），
  没有人工 priority 字段；
- 存储 `<workspace>/state/usage/backlog.json`；refresh 合并已有状态（dismissed/accepted 不丢），
  新候选按分数排序；
- 查询：`CandidateBacklog.query(status, limit, min_score)`、`UsageReadAPI.backlog()`、
  `python -m partner.usage.backlog --workspace <ws> [--refresh]`；
- **不阻塞前台**：`schedule_refresh(workspace)` 用 daemon 线程后台刷新，调用立即返回；
  daemon/控制台可周期性调用，前台 turn 不等待。
