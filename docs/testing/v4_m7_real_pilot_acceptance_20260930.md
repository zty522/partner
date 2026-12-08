# Partner v4 M7 真实纵向 pilot 验收（2026-09-30）

## 权威结论

- Job：`job_530adc11135d40d8`
- Suite：`v4_2de8db0f63a90d95`
- 状态：`completed_valid`，6/6 子 Flow completed，全部硬门通过
- 回归：`1511 passed / 4 skipped / 2 warnings`
- 渠道：01 QQ 文本与 PDF 均 HTTP 200，PDF SHA-256 `98e27164a0713f84d19165bc5e5bd616ac3cd41fca34380d99ed82c6e8d07d75`

## 真实三轨

1. 项目轨真实调用冻结 DAVIS/HGB runner；相同数据、GroupKFold 和预算下，target_kmer32 使 RMSE 从 `0.790061` 降到 `0.686193`，改善 `0.103868`。
2. 主动学习第一 Episode 从 Hermes README 的冻结字符区间得到 `$HERMES_HOME/hermes-agent`；A 不读、B 读取但屏蔽内容、C 读取并消费。Settlement 后从 C 的真实输出派生只读 memory，第二 Episode 的 C 再消费该 memory，形成 source→memory→action→effect 链。
3. 自进化读取两个真实历史 Job 的 `finished_at_precedes_last_update` 异常。候选只在隔离副本 replay 当前 `job_repository` 归一化机制并绑定生产源码哈希，不由 LLM 直接写生产文件。第一个 Settlement 发布 repair rule，第二个历史缺陷消费；第三个干净负例 effect=`0`，正确 rejected。

## 运行中发现并修复的问题

- 旧 worker 热加载不到新执行器；验收改为修改代码后重启 worker，失败 Job 保留且不计结果。
- Qwen 曾把隔离 replay 描述成生产 patch；现在 Event 冻结 runtime arm contract，LLM 计划若越界会收到一次结构化重写反馈，仍越界则类型门失败。
- Suite 曾在子 Episode 失败后生成 `invalid` 报告但顶层 Job completed；现在 `all_child_flows_completed` 是硬门，`suite_close` 会把 hard-pass=false 传播为 Job failed。
- reference 报告和消息曾硬编码 12/6 Episode 与“可靠负例”；现在按 execution mode、实际数量、真实 RMSE、真实/负结算动态写作。
- 首次 QQ wrapper 使用标签作为 sender-id，平台正确拒绝；最终验收使用实例绑定的真实 OpenID，未手改队列或伪造 ACK。

## 消息与报告

一次有效运行固定发送 5 条由专门 Event 生成的消息：开始、项目轨、主动学习轨、自进化轨、最终总结。最终消息直接报告 DAVIS RMSE、学习消费、自然缺陷、干净负例、跨轮链与结论边界。PDF 为 5 页浅绿色研究报告，正文以研究问题、方法、分轨结果和跨轮证据为主，Event/Flow 与硬门放在附录；Web、Markdown、PDF 和机器 JSON 同源。

## 结论边界

M7 是真实机制 pilot，不是总体能力估计。它只有一个 DAVIS seed、两个学习 Episode 和两个同类自然缺陷。下一阶段需要扩大独立项目 seed、外部来源类型、未见下游任务和自然缺陷类别，并预注册分层统计；不能把本次 bootstrap 区间当作总体显著性。
