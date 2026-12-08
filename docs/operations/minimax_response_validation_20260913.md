# MiniMax 正式答案校验修复（2026-09-13）

问题：旧任务 job_74fb84aa09a54355 的 understand_3 和 job_9bb320dcf80b4337 的 critic 均在 HTTP 成功后报空结果，输出 token 均达到 4096。原始响应未存储，不能断言历史请求一定仅含推理。

改动：DirectAdapter 认知默认 8192 token（显式上限优先，PARTNER_COGNITIVE_MAX_TOKENS 可配置）；call_model 使用单次 HTTP 入口，最多三次，先移除推理再校验，拒绝未闭合推理和 finish_reason=length。API 日志保留 finish_reason，逐次清空 usage，向调用方传递 HTTP/超时错误类别。意图审议要求把自行选择的参数放入 assumptions，结构域和物种缺乏证据时保持 unknown。

认知调用不再嵌套五乘五次重试。execute_task 的原有动作循环保持原有重试预算。HTTP 成功只表示传输成功，不表示 Event 或业务任务成功。

聚焦回归：test_cognitive_response_budget、test_direct_api、test_cognition_adapter、test_sprint36_pure_event_runtime 共 31 passed。覆盖纯推理、未闭合推理、空响应、截断响应的有界重试，以及显式预算和 finish_reason 传递。

在线验收进行中：MiniMax，02 来源、原 OmpA 请求，使用原有共享队列和资源调度；QQ 交付以渠道 ACK 为准。

## 在线结果与补充修复

Job `job_84ee90fcc6564dc2` / Flow `flow_545372d6f53d4289` 于 2026-09-13 01:03:40（北京时间）失败，失败节点 execute，原因 Event exceeded 300s timeout。此前 understand_1/2/3、recall、inspect、hypothesis、critic、select 全通过。counter_read 输出 7910 tokens，synthesize 5678，critic 5488，均 finish_reason=stop；hypothesis 前两次 length/8192 被拒绝，第三次 stop/4316 通过。意图契约 C2 保持待证据核实，自选参数列为 TBD assumptions。

未获得本轮候选分子、对接结果或 PDF/QQ 交付 ACK，不宣称端到端成功。请求由 Application service 以原 02 QQ 会话上下文入队；不是通过 QQ 网络发送的入站消息。

补充：截断后下一次认知尝试提高额度，最多 16384；HTTP 外层超时的线程池改为 shutdown(wait=False)，避免 context manager 等待后台线程抵消超时。以上补充需后续完整在线复验；本轮在线任务使用此前加载的 8192 默认版本。

已确认的后续独立缺陷：execute_task 的 240s deadline 只在动作循环顶部检查，内部五次 HTTP 重试及单命令 300s 上限可越过 Event 的 300s 总预算。需要把剩余时间贯穿请求、退避和命令执行，并支持取消在途动作。本次未改造该执行器，不得把当前测试记为业务通过。

最终聚焦回归：41 passed（10.05s）。失败任务终态后重载共享 Worker，防止旧在途重试继续执行，并加载补充修复。未清除历史任务或账本。

IssueRecord：MINIMAX-ANSWER-20260913，状态 fixed-with-focused-tests，在线认知链通过；EXECUTE-DEADLINE-20260913，状态 open，证据为上述 Job 的 execute 超时终态。候选修复的业务验收结论 inconclusive，不能晋升为“分子生成已完成”。
