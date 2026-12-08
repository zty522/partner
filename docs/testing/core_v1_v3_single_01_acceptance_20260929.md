# Core v1 / Expected Run v3：01 单任务真实验收（2026-09-29）

## 验收范围

本次只提交一个实例 01 Job：`job_36b8bd7129804580`，项目 `molecular_generation`，主 Flow `project_cycle@3.1.0`，嵌入 benchmark `bench_c2018cd1841b46ce` / `pk_target_feature_v1`。02、03 未启动。执行使用按 `root_job_id` 限定的有界 worker；Partner 长驻 worker、Hermes cron 均保持停止。

## 实际终态

终态为 **failed，不能计为 v3 通过**。项目父 Flow 完成 `initialize → iterate → benchmark`，在 `benchmark_settle` 失败。没有进入项目综合评估、研究 PDF、运行后 Partner 审查与自进化，因此也没有运行 02、03。

首个因果失败发生在第一轮 `project.action_execute`。Qwen provider 的长任务模型选择错误地把 `deepseek-v4-pro` 发往 Qwen 端点，动作在多次硬超时后以 `action model-turn budget exhausted` 失败。全局 HTTP Session 又被超时后仍存活的线程复用，后续 `reflect`、`iteration_next_decide`、benchmark subject proposal 和消息编辑连续收到 TLS EOF/reset。

benchmark 控制 Flow 虽完成确定性聚合和 `invalid` Settlement，但 baseline/candidate 两个 subject 的 LLM proposal 失败，因而没有有效 arm metrics；之后 benchmark 消息编辑也失败，整个子 Flow 终态为 failed。父 Flow 正确拒绝把这个结果当作已完成 benchmark。

## 渠道与可观察性

Web Observatory 在 `http://127.0.0.1:8765/` 启动并能读取 Job。QQ Bot 01 完成 token、WebSocket、READY，开始/计划/Event 消息确实获得 `.sent` 回执。

等待后台动作期间，worker 每次轮询都重复发布同一 Event 的“开始/等待”，共形成 433 个出站对象，其中 118 个已发送、315 个未发送。未发送对象已移动到：

`partner_workspace/state/application/outbound/01/cancelled/job_36b8bd7129804580/`

它们保留审计证据，但不会在下次启动 QQ 时继续发送。

## 本轮后修复

1. Qwen 长任务沿用 `api.json` 的 `qwen3.8-flash`，不再注入 DeepSeek 模型名。
2. 每次 HTTP 尝试使用独立、代理关闭、`Connection: close` 的 Session；硬超时线程不再污染后续请求。
3. 冻结 benchmark subject 的 propose/critic/select 从 public arm contract 确定性生成，不依赖 LLM 可用性；实际 arm 执行和评价器仍保持原冻结协议。
4. lifecycle start/wait 使用 `(flow_id,node_id)` 状态去重；一次 Event 的开始和等待各最多发布一次，Event 终态后清除标记。
5. 保持 `presentation.py` 的事实审计要求，没有加入“模型不可用即绕过事实审计”的路径。
6. 修复后真实 Qwen action 探针以 `qwen3.8-flash` 返回 200，耗时约 0.76 秒。

## Expected Run v3 对照

| 项目 | 结果 | 证据/说明 |
|---|---|---|
| 当前任务动态 Flow | 部分满足 | 动态 round blueprint 与 `project_cycle_round` 已生成 |
| 每个 Event 有输入、输出、证据 | 部分满足 | 已运行 Event 有 ledger/flow output；运行日志路径仍需通过 Web trace 索引统一查看 |
| LLM 决定迭代轮数 | 不满足 | 第一轮 decision Event 因 provider 连接错误失败，未进入第二轮 |
| baseline/candidate 真实执行 | 不满足 | benchmark subject 在修复前的 LLM proposal 处失败 |
| 主动学习被后续行动消费 | 不满足 | 未到达主动学习子 Flow |
| 自进化只改 Partner 自身 | 未验收 | 未到达 post-run audit/evolution |
| Web/QQ 全阶段消息 | 不满足 | 起始/计划/阶段消息送达；后续因消息风暴与 Job 失败未完成 |
| 研究型 Web/PDF 报告 | 不满足 | benchmark Markdown 为 invalid；研究 PDF 未生成 |
| benchmark 可复算判定 | 部分满足 | manifest/guardrail/settlement 存在，但 arm evidence 无效，判定为 invalid |

## 停止条件

本次唯一 01 已真实终止并保留失败证据。Partner worker、Web 与 QQ 临时服务均已停止。根据“01 通过后再运行 02、03”的约束，本次没有启动 02、03。
