# Sprint 38 / Expected Run v2 实现与真实验收

日期：2026-09-27  
结论：**Sprint 38 的运行时架构和一轮/四轮动态性条件已实现；两轮真实研究闭环通过 14/14 效果门。Expected Run v2 的通用产品合同基本满足，但文档中的“本样例恰好成功运行四轮”尚未由同一个全成功 Job 证明，因此不能把 v2 整体标成无条件完成。**

## 1. 真实运行样本

| Job | 用途 | 真实结果 |
|---|---|---|
| `job_ee21e6108c7d450c` | 一轮即停止 | 1 个动态项目轮，根 Flow completed；证明轮数不是静态三轮模板 |
| `job_8e8f28cc1a8243df` | 四轮压力样本 | 实际创建 4 个项目轮和 1 个主动学习 Flow；第 3、4 轮动作预算失败被保留，效果验收未通过 |
| `job_3eed69e4ca164300` | 主动学习负例 | 暴露 `download_plan` 未消费和失败 handoff 仍继续的问题；原失败保留，代码已修复 |
| `job_df95152397f94b3f` | 模型超时负例 | 来源检索成功，第二轮 Qwen 三次 90 秒超时；原失败保留，随后压缩动作上下文 |
| `job_92993e22d7954de8` | 最终真实研究闭环 | 2 个项目轮、主动学习、匹配比较、报告、自进化审计全部完成；确定性验收 14/14、100 分 |
| `job_7b2b4f8ccdf041c7` | 当前报告再发行 | 用最终报告代码重新生成 4 页研究优先 PDF，2 张结果图，无本地路径泄漏，报告 Flow 全部完成 |

最终研究 Job 的 baseline RMSE 为 `0.7885014888124194`，candidate RMSE 为 `0.6495254264158992`，绝对改善 `0.13897606239652027`（17.63%）。五个冻结 target-group folds、seed 和 data hash 完全复用且泄漏检查通过。10,000 次配对 bootstrap 的 95% CI 为 `[0.12909678694803411, 0.1489136203431503]`，单侧 p 值为 `0.0`。

主动学习实际读取 DeepDTA 原始论文（`https://arxiv.org/abs/1801.10193`）与代码来源，生成 ready handoff；第二轮显式消费 handoff 并完成 downstream matched comparison。该证据证明学习进入了后续设计，不将全部 RMSE 改善因果归于阅读行为。

## 2. 与 Expected Run v2 逐条比较

| v2 条款 | 状态 | 证据与判断 |
|---|---|---|
| 用户先看到研究结论 | 通过 | Web 默认“研究报告”；首屏展示 RMSE、改善幅度和真实性状态，不用 Event 数冒充研究结果 |
| 动态项目迭代 | 通过 | 父 Flow 的重复 owner 动态创建 `project_cycle_round@3.0.0`；真实出现 1、2、4 轮三种运行 |
| LLM 决策 + 确定性预算门 | 通过 | 每轮 `next_decide` 产生下一假设/路由，`budget_guard` 检查预算、重复和可执行性；默认上限 5、硬上限 20 |
| v2 示例成功四轮 | **未完全满足** | 四轮 Flow 真实生成，但第 3、4 轮执行失败；成功研究样本是两轮。不能用架构动态性替代四轮科学成功 |
| 主动学习按知识缺口插入 | 通过 | 第一轮 Settlement 路由到独立 `active_learning` Flow；失败 handoff 现在 fail-closed |
| 学习被下一轮消费 | 通过 | ready handoff、真实来源、第二轮消费和 matched comparison 四项同时成立 |
| 自进化目标与项目 RMSE 分离 | 通过 | 研究结束后审计 Partner 机制；最终样本无可靠机制问题，零候选 `no_change` |
| 自进化候选次数动态 | 代码与回放通过 | 固定两次已删除；0 次真实路径完成，3 次尝试由测试回放证明。尚缺一次真实外部模型的多尝试成功运行 |
| Web 信息分层 | 通过 | 六个标签分离研究、迭代、Event/Flow、产物、自进化和消息；研究页新增协议、比较图、CI、学习影响和边界 |
| PDF 研究内容不少于 80% | 通过 | 原完整运行按实际 PDF 文本计算为 97.3%；再发行 PDF 4 页、1442 字符、3 张图、无布局错误和本地路径 |
| 研究图而非运行元数据图 | 通过 | 再发行报告选择 baseline/candidate 柱图与 5-fold delta 分布；运行图只放短附录 |
| 运行图来自真实日志 | 通过 | `flow_graph_project → render → verify`；Web/PDF 冻结图同为 5 flows、91 nodes、98 edges |
| 消息随真实轮次变化 | 通过（代码最终修正） | 最终研究 Job 的 standard 模式产生 11 条；每轮含假设、结果、路由和下一步。主动学习未来 handoff 的提前宣称已增加确定性改写和回归测试 |
| 失败与未知如实展示 | 通过 | 四轮动作失败、检索失败、模型超时均留存为负例；未消费学习和未完整报告会使验收失败 |

## 3. Sprint 38 六项完成条件

1. **通过**：主链不存在固定 `round_one/round_two/round_three` 展开；轮次来自 Settlement 决策。
2. **通过**：自进化不再固定两次候选，使用可重复 attempt owner 和预算门。
3. **通过**：Web 与 PDF 运行图来自同一真实投影并逐项核验。
4. **通过**：Web 默认页与 PDF 正文均以研究问题、方法、结果、统计不确定性和边界为主体。
5. **通过架构条件**：已有真实一轮和真实四轮 Job，证明动态轮次；四轮 Job 并非科学成功样本。
6. **通过**：停止、失败、预算和未证实结论保留并影响验收，不由根 Flow completed 掩盖。

因此 Sprint 38 可标记为 **Implemented / architecture accepted**。Expected Run v2 应标记为 **conditionally accepted**：通用闭环有真实成功证据，指定的四轮科学叙事仍需一次从第一轮到第四轮全部有效的同 Job 运行。

## 4. 可直接复核的产物

- 确定性效果验收：`partner_workspace/state/benchmarks/run_acceptance/job_92993e22d7954de8.json`
- 完整运行日志：`partner_workspace/state/run_logs/job_92993e22d7954de8/events.jsonl`
- 当前研究 PDF：`partner_workspace/state/event_runtime/work/job_7b2b4f8ccdf041c7/项目进展报告.pdf`
- PDF 逐页截图：`partner_workspace/state/acceptance/sprint38_v2_final_pdf/`
- Web 研究页截图：`partner_workspace/state/acceptance/sprint38_v2_web_research_final.png`
- Web 迭代页截图：`partner_workspace/state/acceptance/sprint38_v2_web_iterations.png`
- Web Event/Flow 页截图：`partner_workspace/state/acceptance/sprint38_v2_web_eventflow.png`

## 5. 本轮验证

- 动态循环、消息、报告、Web 和动作边界聚焦回归：`142 passed`；Web/报告子集再次为 `47 passed`。
- 前端在 Linux 本地临时构建目录恢复依赖后，TypeScript 检查和 Vite production build 通过。扩展盘上的旧 `node_modules` 发生 9p rename/`ENOTEMPTY`，未作为应用代码失败处理。
- Playwright 对真实深链接进行浏览器检查：验收分 `100`，4 个研究内容卡片、9 个运行阶段、5 个 Flow、首批 40 个业务 Event 均可见。
- 当前报告逐页人工查看：科研结果图可读，无原始长指令、本地路径或“尚未做 bootstrap”等过时表述；运行图附录较小，但完整交互图保留在 Web 审计页。
- 全仓回归首次为 `1460 passed / 1 failed / 4 skipped`；唯一失败是“调用方未传报告策略且用户明确要求不生成 PDF”被默认 milestone 覆盖。修复为“显式 transport 策略优先、未传时采用意图中的明确策略”后，相关服务回归 `30 passed / 1 skipped`，索引/文档回归 `32 passed`。修复后未重复耗时 8.5 分钟的全仓 sweep，因此不把它写成一次全仓全绿运行。

## 6. 仍需下一阶段证明的事项

1. 用一个新的真实 Job 完成 v2 文档所述四轮科学序列，而非仅生成四轮拓扑。
2. 触发一个真实、可复现的 Partner 缺陷，验证动态自进化多尝试、apply/reload/production verify 全链；当前真实最终样本正确停在零候选。
3. PDF 仍可进一步减少第 1、3 页留白，并提高附录运行图字号；这些是版式质量问题，不影响本次数据与结论真实性。
4. 本轮最终消息防提前宣称和 round-1 执行边界是在成功 Job 后追加的代码硬化，已有回归测试，但没有为了改一句消息而重跑昂贵研究实验。

## 7. 2026-09-28 第 3/4 轮与 QQ 专项复核

### 原因定位

旧四轮 Job `job_8e8f28cc1a8243df` 的第 3、4 轮均在 `project.action_execute` 内耗尽模型交互预算，命令数和业务产物数都为 0。随后反思 Event 又把无证据的运行故障解释成“27 条样本、数据不足、需要外部数据”，并触发了错误的主动学习。另一个模板缺陷把第 3/4 轮的前序记录仍写成“第一轮”和 `round_one.json`，会诱导规划回退 baseline。

QQ 未发送有两层原因：旧 Job 的 intake 合同是 `channel=web`、`delivery_channels=[web]`；生命周期通知还会把显式双渠道覆盖回 Web-only。实例 02 虽有真实历史 C2C 入站记录，但新版 `bot_id.json` 没迁移该已验证 OpenID，因此 Web 入口也无法构造严格收件人引用。

### 已修复

- 第 N 轮只引用 `round_{N-1}`；显式阶段指令被冻结到对应蓝图。
- 无命令、无产物的 runtime failure 只能保持原协议做有界恢复，不得生成数据稀缺、科学结论或主动学习路由。
- 反思引用其他 Job 证据时触发 current-verifier allowlist，清除污染结论。
- 用户明确声明下一阶段“不得搜索/新数据”时，预算门确定性否决额外主动学习。
- 空的大上下文响应立即进入精简动作救援；成功命令 + 结构化数据可恢复执行终态，日志/Markdown 不再冒充业务数据。
- paired/fold/guardrail 审计成为类型化确定性 Event 执行路径，动作 LLM 不可用时仍可生成真实 `final_audit.json`，后续 Verify/Settlement 独立裁决。
- 本地主动学习支持显式 `local_learning_root`，读取 manifest、README 和执行器并做原始字节/文本双哈希；声明本地来源时不再先联网。
- Web 双渠道入口只使用实例唯一已验证 QQ 绑定；旧版真实 C2C 记录完成一次性迁移。消息正文只审查一次，再同步投影 Web 和 QQ。
- QQ `.sent` 现在保存官方 HTTP 状态和平台消息 ID；PDF 回执保存同一文件 SHA256。

### 真实运行证据

`job_d47d53df4b034f5a` 从双渠道消息开始，实际创建四个项目轮和一次主动学习：第 1–3 轮 Verify 通过，第 2 轮后没有再插入第二次主动学习，第 3 轮产生独立复核产物；第 4 轮因 Qwen 完整提示和精简救援都返回空响应而如实失败。该 Job 随后由 Partner Event 生成 PDF，并在 QQ 形成 17 个 `.sent` 回执；每个回执都有 HTTP 200 和平台消息 ID，PDF SHA256 为 `62fe599caee96acee514f7d4282e98d33e52933b181f6f668216cd7ec2946e4b`。

类型化恢复 Job `job_bf9f01118cd64890` 使用主 Job 冻结的两臂产物完成第 4 阶段：30,056 个样本逐 `sample_id`/`y_true` 配对，5 folds 完整，data hash、fold、seed 一致，泄漏、官方 test、预算、MAE 和 R2 guardrail 全通过；RMSE 改善 `0.13897606239652027`，确定性 verdict 为 `accept`。Job、报告、自进化审计和终态均 completed。QQ 共 15 个 `.sent` 回执，全部含 HTTP 200 和平台消息 ID；PDF SHA256 为 `7d6f15778cc33527e35dc01b49e6a6ec7deb58d950e99e13be7428e805c2c643`。

结论边界：第 3、4 阶段都已有真实成功执行证据，但第 4 阶段成功来自与主 Job 关联的恢复 Job，因此“同一个 Job 四轮全部成功”仍不能标成通过。当前机制已能在动作 LLM 不可用时可靠完成这种确定性审计；下一次完整四轮运行应直接命中该类型化 Event，不再产生恢复 Job。
