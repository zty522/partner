# Web、QQ 与日志三视图真实验收（2026-09-26）

## 目的

用户需要直接检查 Partner 收到的消息、生成的 Flow、逐 Event 输入输出、项目推进、主动学习、自进化和交付结算，不能只依赖开发者口头总结。本轮要求 Web、QQ 命令和磁盘日志读取同一个 per-Job 事实投影。

## 修复

1. Worker 在权威 Job 终态后追加一次幂等 `job_terminal`，Markdown 和 JSONL 均记录状态、完成/失败/跳过节点与最后输出。
2. Web 增加最终状态卡和项目推进、主动学习判断与执行、Partner 自进化、消息与报告交付四条证据链；每个 Event 仍可按需读取完整脱敏生命周期。
3. QQ 增加 `/flow`、`/events`、`/event` 和 `/result`；这些命令直接调用 Web 使用的 `run_trace` 读模型。
4. 修复 `channel=web` 落入 QQ 默认分支的问题。Web 现在产生 `web_visible/run_trace` 回执，不创建 QQ outbox；周期 ACK 接受这一 pull-channel 可见性，但不声称用户已经阅读。
5. QQ daemon 增加 `--commands-only`，允许在线查询而不主动清空历史 outbox；状态明确为 `ready_commands_only`。

## 发现缺陷的第一轮

`job_84423b2ebd2245a6` 完成 39 个 Event 和两个 Flow，但 `send/final_send` 把 Web 的 `local-operator` 错当 QQ 收件人，`text_ack/final_ack` 等待后失败，`delivery_verified=false`。该 Job 与失败输出完整保留；两条错误待发文件改名为 `.superseded` 并写明原因，没有删除证据。

## 修复后的第二轮

- Job：`job_7560e460d9b84155`
- instance/project：`02 / molecular_generation`
- 终态：`completed`；显式 terminal record 已写入
- Event：56 个，113 条生命周期记录（含一次 waiting）
- Flow：`project_cycle`、`project_cycle_round`、`active_learning`，三者均终态 completed
- 父 Flow：28 completed、0 failed、14 skipped
- 项目子 Flow：`execute` 真实失败；verify/reflection/settlement 继续并保留失败边界，未虚构科学改善
- 主动学习：19 个归类 Event；完成问题、来源计划、检索、阅读、交叉核验、合成、采用候选、matched verify、handoff 与 belief update。外部数据抓取没有形成已验证下游改善，impact 明确留待下一项目轮比较
- 自进化：partner audit、evolution gate、evolve 均执行；没有可复现的 Partner 机制缺陷，结果 `no_change`
- 交付：`send/text_ack` 与 `final_send/final_ack` 都是 Web 可见回执；`delivery_verified=true`；该 Job 没有 QQ outbox 文件

## 前端与运行状态

Web：`http://127.0.0.1:8765/?job=job_7560e460d9b84155`。

实例 02 QQ Bot 已用 `--commands-only` 连线，平台 Ready 回执为 bot `partner02`，状态文件为 `delivery_ready=true, status=ready_commands_only`。发送 `/job job_7560e460d9b84155` 可看四条结果链；`/flow` 看节点；`/events` 分页；`/event ... text_ack` 看 Web 回执输入输出；`/result` 看终态。

磁盘日志：`partner_workspace/state/run_logs/job_7560e460d9b84155/RUN_LOG.md` 与 `events.jsonl`。

## 验证

- 前端 TypeScript typecheck 与 production build 通过。
- Web/QQ/交付/周期专项最终回归：54 passed。
- 较早的组合回归：60 passed。
- `git diff --check` 通过。

本轮证明的是可观察链和一次具体运行的真实性。项目 `execute` 的失败与主动学习未形成下游改善仍是负证据，不能据此声称 Partner 已经实现长期自主提升。

## 补充：由 Event 生成产物并真实发送 QQ

用户指出产物与总结不能由操作员手工拼装。实现随即改为 `pdf_report@2.1.0`：

1. `presentation.run_summary_collect` 从源 Job 的权威 trace 生成 `结果总结.md` 和 `运行总结.md` 并登记 Artifact；
2. `report_sources_collect` 同时消费总结产物与原始证据；
3. 图件、草稿、主张审查、PDF 渲染和 PDF 质量检查仍分别由 Event 完成；
4. `presentation.summary_message_compose` 生成同时包含“结果总结”和“运行总结”的 QQ 消息；
5. `delivery.send_pdf` 请求真实 QQ 投递，QQ bridge 收到平台成功后写 `delivery.channel_ack`，并把 ACK 投影回 per-Job run trace。

第一份报告 Job `job_929779ca6f994bc7` 因 LLM 生成的标量图参数不可执行而被确定性验证拒绝，没有发送。修复报告 Job 继承源周期约束、只从已经验证可执行的图件选项中选择后，`job_f1a35ac811744499` 完成：

- summaries Event 生成两个 Markdown 总结；
- 三张来源绑定证据图生成并回读；
- 报告主张审查通过；
- PDF 解析、正文、页面边界检查通过；
- QQ 消息包含“结果总结”和“运行总结”；
- QQ 平台回执确认文本、一张证据图和 PDF 全部发送；
- `delivery.channel_ack` Event 为 completed，并出现在 Web/Event 日志中；
- 最终 PDF 为 `项目进展报告.pdf`，205352 bytes。

网页可直接查看报告 Flow：`http://127.0.0.1:8765/?job=job_f1a35ac811744499`。Event Runner 现会逐点登记所有真实 `files` 输出；Web Artifact API 统一 `type/size_bytes` 字段并提供带实例授权的下载入口。

补充变更专项测试为 85 passed；Artifact/Web/报告/QQ 组合复验为 68 passed。真实外部 QQ ACK 是单独的运行证据，不由单元测试替代。
