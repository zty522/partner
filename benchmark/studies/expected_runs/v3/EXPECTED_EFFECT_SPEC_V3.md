# Expected Effect Specification v3

## 1. 总体成功定义

收到一条带实例、任务类型和 benchmark 标志的消息后，Partner 必须保存原消息，生成可审计 Flow，并由 Event 逐步执行。每个 Event 记录输入摘要、输出摘要、证据、耗时和终态；每个 LLM Event 另记录不含密钥的 `provider/model/call_id/purpose/status`。主 LLM 必须来自 `partner_workspace/config/api.json` 的 Qwen 配置，Jev 与世界模型只能作为有明确标签的辅助或影子判断。

“Job completed”要求业务 Flow 终态、报告产物完成、网页可见、所有必需 QQ 消息与 PDF 都获得平台 ACK。若业务已完成但交付未 ACK，用户界面显示 `delivery_pending`，不能显示完全成功。

## 2. 01：分子项目迭代

触发消息指定项目 `molecular_generation`、动态轮数上限和 benchmark 协议。预期主 Flow 每轮为：

`state_inspect → question_freeze → hypothesis → candidate_portfolio → novelty_guard → commitment → execute → deterministic_evaluate → settlement → iteration_decide`。

若上一轮 `maxmin_fingerprint` 被拒绝，下一轮不得再次提交同一方法和同一输入。运行器从追加式 `molecular_method_history.jsonl` 读取已试方法，选择尚未测试的声明方法；外部显式候选仍需通过 allowlist。每一轮都保存 baseline、candidate、比较与哈希。LLM 只提出和解释，确定性评价器负责数值与 guardrail。

实质进展可以是：满足冻结阈值的新方法；生成并通过有效性、唯一性、性质和新颖性门的新分子集合；或一个改变下一轮搜索空间的可靠负结果。重复执行同一 canary 不是新进展。

## 3. 02：主动学习

预期 Flow：

`source_index → novelty_guard → local_read → quote_bind → local_code_compare → idea_record → adoption_commitment → downstream baseline → candidate adoption → matched_compare → learning_settlement`。

来源读取先查 `source_reading_ledger.jsonl`。存在未读材料时不得选择相同 SHA-256 的已读来源。每条想法必须绑定来源哈希、节选哈希和逐句引文。`idea_record` 只证明形成假设；只有同输入、同预算的下游 baseline/candidate 比较达到预声明阈值，才能声称主动学习带来改善。若用户关闭 `evolution_cycle`，`evolution_apply` 自动归一为 false，链路在“待验证想法”诚实结束。

## 4. 03：Partner 自进化

触发消息指定 `mode=self_improvement, scope=partner`，观察对象是已有 Job 的 Event 日志。预期 Flow：

`recall → observe_plan → observe_execute → evidence_seal → opportunity_assess → opportunity_select → autonomous_evolution child → outcome_settle → memory_consolidate → report → delivery_settle`。

子 Flow 必须依次完成：症状复现、独立因果诊断、读取真实目标源码、冻结预期、先写测试、测试因果审查、baseline 红灯、最小候选、candidate 绿灯、独立回归、匹配比较、晋升决策、生产应用、fresh-process 验证、原场景重放。测试导入失败、fixture 错误或断言没有覆盖所选问题时，结论只能是 inconclusive；不得将安全拒绝写成修复成功。

实质进展判据：至少一个此前可复现的 Partner 机制缺陷在相同输入下由失败变为通过，独立回归不恶化，生产环境与原场景重放均通过。一次失败实验只增加 `lesson`；只有独立重复证据才可激活 habit/growth。

## 5. 消息、网页与 PDF

收到消息、Flow 规划、重要 Event 开始/完成、每轮 Settlement、需要人工介入、最终结果和 PDF 交付都由消息编辑 Event 生成。网页默认页展示研究问题、方法、数据、结果图、结论、限制和下一步；Event 时间线位于审计标签。PDF 同样以研究内容为主体，Event/Flow 图放复现附录。网页和 PDF 从同一个真实 `graph.json` 生成图，不能手绘一份与运行记录不一致的图。

QQ 与网页使用同一语义消息对象。渠道发送器只做渲染和投递，保存 platform message ID、时间与 ACK。报告 Event 生成 Markdown/HTML/PDF 及 manifest，交付 Event 发送 PDF；人工脚本不能代替这些 Event。

## 6. Benchmark 评分

硬门：数据/目标泄漏、伪造执行、缺失产物、模型身份不明、重复候选冒充迭代、无 ACK 冒充交付成功，任一出现即该链失败。

四类分数各 0–100：研究进展、因果可信度、Event 可观测性、用户交付。确定性检查给出事实项；LLM/Jev 只评价表达质量、方案合理性等软项，并保存输入、模型回执和理由。总分不能覆盖硬门失败。
