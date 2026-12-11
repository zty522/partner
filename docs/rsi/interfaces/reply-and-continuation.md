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

## 回复正文是首要内容，交付物是辅助

- 研究/项目/cycle 轮 critic 上限 2000 字；正文要求完整讲清主要发现、关键证据、限制/下一步，
  可以比报告更完整，甚至与报告重复；交付物只是辅助。
- 气泡默认只展示最多 2 个可读报告（report_markdown/report_pdf）；
- **critic 不得把研究/项目完整汇报压缩成 1-4 句状态通知**；即使验收未通过，也必须保留已执行内容、已获取证据、缺失项和限制；
- 只有用户明确要求（报告/表格/图片/PDF/CSV/指定文件等）才额外展示表格/图片/JSON；
  过程数据、中间 json/csv 仍留在运行记录，不进入气泡；
- execute 提示词要求默认只生成 1-2 个用户可读最终报告，过程数据不登记为用户交付产物。

## 多轮续跑上下文

- 用户上传的附件在首轮提取文本摘要，写入 `intent_contract.attachment_excerpt`；
- 续跑 job 从同一 `root_event_id` 的所有历史 Job 收集附件路径，重新提取摘要并加入续跑 request；
- 续跑 `intent_contract.round` 记录真实轮次（不再都是 1），round_plan 用它选择 `round_NNN.json`；
- 因此后续轮次的 round_plan/source_retrieve 能看到项目书主题，而不是只用“继续上一轮”这句空话。

## 续跑气泡可见性

续跑 Job 终态由 executor 写入 `state/evolution/continuation_outbox.jsonl`；web 读取会话时
把对应的续跑结果投影为一条 assistant 气泡（含轨迹/产物，`extra.continuation=true`），
在内存投影中按 `job_id` 幂等去重，不改写 append-only 会话文件。

## notes 的项目/root 隔离

round_plan 读 notes 时按 **证据 provenance** 过滤：

- 没有 evidence_refs 的通用笔记保留；
- evidence_refs 指向同 root chain 任意 Job 的笔记保留；
- evidence_refs 全部指向其它 Job 的笔记排除（防止旧项目污染新项目规划）。

这是按 root chain 的通用隔离，不按任务主题/关键词硬编码；白名单来自
`state/application/jobs` 同 root_event_id 的 Job id。

## 用户显式轮次预算

用户原文出现“至少/连续/迭代 N 轮”时，`start_work` 会把 `execution_constraints.max_rounds`
设为 N（2-10 范围），让 round_plan 从第一轮起走多 flow 规划；否则使用项目默认轮数。

## 已知限制

- `round_plan.flows` 目前是**建议性计划**：worker 每轮只启动一个 `project_iteration` 续跑 Job，
  不会自动执行计划中的多个子 flow，也不会并行跑多个候选 flow；多候选轮次尚未实现；
- 子 flow 执行、候选比较与择优仍是下一阶段工作。
