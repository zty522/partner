---
id: rsi_interface_reply_continuation
title: 研究/项目回复内容与多轮续跑上下文
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, reply, continuation, context, attachments]
schema_ref: ""
max_chars: 10000
---

# 研究/项目回复内容与多轮续跑上下文

## 回复正文（不是只给产物链接）

- 研究/项目/`project_cycle_round` 消息的 critic 上限从 180 提高到 **800 字**；
- message_compose 明确要求把**主要发现、关键证据、限制**写进正文，交付物链接只是附加；
- 普通短问答仍保持短（默认 240，direct answer/detailed 400），不扩写。

## 多轮续跑上下文

- 用户上传的附件在首轮提取文本摘要，写入 `intent_contract.attachment_excerpt`；
- 续跑 job 从同一 `root_event_id` 的所有历史 Job 收集附件路径，重新提取摘要并加入续跑 request；
- 续跑 `intent_contract.round` 记录真实轮次（不再都是 1），round_plan 用它选择 `round_NNN.json`；
- 因此后续轮次的 round_plan/source_retrieve 能看到项目书主题，而不是只用“继续上一轮”这句空话。

## 已知限制

- `round_plan.flows` 目前是**建议性计划**：worker 每轮只启动一个 `project_iteration` 续跑 Job，
  不会自动执行计划中的多个子 flow，也不会并行跑多个候选 flow；多候选轮次尚未实现；
- 子 flow 执行、候选比较与择优仍是下一阶段工作。
