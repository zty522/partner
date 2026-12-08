# Expected message log v3

1. `收到任务`：复述项目、模式、约束、预算、benchmark 标志和双渠道。
2. `Flow 已规划`：列出本次真实 Event 名称；动态子 Flow 在插入时补发。
3. `证据已冻结`：给出输入、哈希、baseline、candidate 与失败条件。
4. `第 N 轮完成`：只陈述机器评价与 Settlement；负结果说明它如何改变下一轮。
5. `自进化/主动学习终态`：区分想法、隔离改善和生产有效三种强度。
6. `最终结果`：研究结论、核心指标、限制、下一步、网页链接和 PDF。
7. `交付确认`：Web 已登记，QQ 文本及 PDF 均带平台 message ID；未 ACK 时明确显示等待。

每条消息由消息编辑 Event 生成，再由 Web/QQ 渠道 Event 渲染。两端语义相同，格式可以不同。
