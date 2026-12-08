# 生命周期消息与报告语义验收（2026-09-27）

## 修复目标

一次 Partner 运行必须把接收、Flow 计划、Flow/Event 生命周期和终态持续投影给用户。消息内容、审查和传输分别由 Event 承担。PDF 必须解释项目研究问题、协议、结果和边界，不能用运行元数据凑图。

## 实现后的事件序列

每个用户可见生命周期节点执行：

1. `notification.lifecycle_compose`
2. `notification.lifecycle_critic`
3. `delivery.send_text`

根任务在 intake 时发送接收和 Flow 计划；运行时为根 Flow 和动态子 Flow 发送开始消息，并为每个业务 Event 发送开始与终态消息。失败、等待和 Flow 终态使用同一流水线。三项 Event 均进入 Event Ledger 与 `state/run_logs/<job_id>/`。

## 报告门禁

- 通用标题不合格；标题必须写明研究对象、候选改动和评价问题。
- 必须包含核心结论、研究问题或冻结协议、结果、主动学习的实际消费与局限。
- `bytes`、`confidence`、token、哈希、退出码和 Event 耗时不能作为研究结果分布图。
- 正式项目 PDF 同时通过事实主张、图件契约、语义可读性和版面解析检查。

## 自动验证

- 消息、报告、网页详情与交付测试：134 passed。
- 生命周期独立 Event、唯一出站文件、真实 worker 与图件回归：30 passed。
- Event Ledger 完整性和 Web 业务更新投影保持可用；生命周期 Event 不再挤掉默认业务更新。

## 真实全链验收：v16

已运行 Job `job_1eea3becf0ea4425`、根 Flow `flow_64a30a039ab94498`。它从原始消息进入，依次完成两轮项目执行、主动学习及下游消费、结果消息、经验/成长/习惯写入、运行后审计、自进化门控、PDF 和终态消息。根 Job 最终为 `completed`，必需节点全部进入 `completed_event_ids`。

生命周期通知并非 worker 直接拼字或直接发包。每个可见节点均留下 `notification.lifecycle_compose`、`notification.lifecycle_critic`、`delivery.send_text` 和渠道 ACK。Event Ledger 中本 Job 共记录 2444 个 Event，其中 lifecycle compose/critic 分别 562 个、文本发送 565 个、渠道 ACK 569 个；数字包含报告修复重跑。实例 02 出站目录最终无待发文件。正文、最终消息、图和 PDF 都取得 `.sent`，报告回执明确含 text/image/pdf 三项且 `pdf_delivered=true`。Web 返回 HTTP 200，并保存独立投影。

首次报告被新门禁正确拒绝：F02/F03 把 3/4 个规划项的 `expected_gain` 当成研究分布。修复后重跑专门报告 Flow；自由草稿仍未达到读者价值时，报告 Event 从已验证测量产物生成结构化证据稿，而非放行难读草稿。最终 PDF 共 3 页、1444 个可提取字符、1 张真实 RMSE 图，无引用、图件或语义错误。标题、核心结论、冻结协议、真实数值、主动学习如何进入第二轮、局限和精简证据索引均可读。

项目证据为 baseline test RMSE `2.0641621672984836`、candidate `0.5615308458136898`、绝对改善 `1.5026313214847937`；数据哈希及显式 split 保持一致。自进化结算为 `inconclusive`，没有通过完整生产验证的 Partner 补丁，因此终态消息如实说明没有获准修改，不能把项目 RMSE 改善冒充 Partner 自进化成功。

本轮也暴露了一个后续性能问题：重试和逐 Event 双阶段通知使运行日志达到约 116 MB。消息语义和渠道完整性已经验收，但通知聚合、恢复重放去重及日志体积应作为下一项独立优化，不能用删掉 Event 证据的方式处理。

### 关键证据

- `state/application/jobs/job_1eea3becf0ea4425.json`
- `state/event_flows/flow_64a30a039ab94498.json`
- `state/run_logs/job_1eea3becf0ea4425/events.jsonl`
- `state/cycles/job_1eea3becf0ea4425/text_ack.json`
- `state/cycles/job_1eea3becf0ea4425/report_ack.json`
- `state/cycles/job_1eea3becf0ea4425/final_ack.json`
- `state/event_runtime/work/job_1eea3becf0ea4425/冻结回归研究_证据审查稿.md`
- `state/event_runtime/work/job_1eea3becf0ea4425/项目进展报告.pdf`
