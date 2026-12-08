# Partner 五实例三小时效果复验（2026-10-05）

## 结论

本轮 **不通过 Expected Effect v4**，也没有完成字面意义上的“五实例各持续运行三小时”。五个正式 Job 全部在三小时 deadline 前终结，最长的 02 仅运行 106.9 分钟；04 在 20 秒内失败，05 在 64.6 秒内以 `no_candidate` 结束。机器评价五项均为 `automatic_pass=false`。

本轮仍取得了三类真实结果：02 的冻结 benchmark 完整执行并确认 `target_kmer32` 令 RMSE 从 0.78891 降至 0.68808；01 完成 6 轮本地内容评分探索；03 完成 2 轮 IL33 产物再分析。但这些局部结果不能证明 Partner 已具备长期项目推进、有效主动学习和自主自进化能力。

机器证据位于：

- `partner_workspace/state/acceptance/five_instance_three_hour_effect_20261005/manifest.json`
- `partner_workspace/state/acceptance/five_instance_three_hour_effect_20261005/evaluation.json`
- `partner_workspace/state/acceptance/five_instance_three_hour_effect_20261005/monitor.jsonl`

## 运行与预检时间线

1. 清理 JobRepository 中 10 个陈旧的非终态投影；旧证据保留，没有删除历史 Job。
2. 确认 Qwen 为默认 provider：执行模型 `qwen3.8-flash`，认知模型 `qwen3.7-plus` 且 cognitive thinking 开启。
3. 启动五个 QQ channel host 和 bounded runtime。初次启动发现旧日志中曾有 `presentation.py` 语法错误；当前源码重新编译通过，随后继续。
4. 01–05 通过统一 `partner_submit.py` 入口投递，Web 与对应 QQ 同时作为交付渠道。
5. 第一版 04/05 虽显式传入 `learning_improvement` / `self_improvement`，却因未附 `scope=partner` 被 LLM 合同降级为普通 `project_iteration`。04 因 45 秒消息审查超时失败；05 普通项目 Flow 错误完成。
6. 在 `partner/application/service.py` 修复显式 improvement mode 的优先级：这两个 mode 无论是否给 scope，都必须选择专用根 Flow。新增回归检查，定向测试 2 项通过；原有 v4/十分钟效果检查 13 项通过。
7. 修复后重提 04/05，根 Flow 分别正确为 `learning_improvement_cycle` 和 `self_improvement_cycle`。
8. 资源调度器把 supervised worker 从 3 缩至 1，旧 Job 在 Event 边界重新占用 worker，04/05 长时间 dispatched。为完成并发验收，额外启动 4 个标准 shared worker。任务内容和结果未人工修改。
9. 04 第一次专用运行因记录目录不在 `workspace/learning_records` 下失败；改用允许目录后再次投递。最终 04 读取了 3 个真实本地来源，但因均已在阅读账本出现，`novel_source_count=0`，随后在 `local_compare` 因 `no source-bound claim` 失败。
10. 所有正式 Job 在 02:20 前终结，早于最早的 03:32 deadline，因此停止 worker 并开始效果审查。

## 汇总

| 实例 | 正式 Job | 根任务 | 时长 | 项目轮 | 已核验证据轮 | LLM 调用 | QQ/交付消息 | PDF | 结论 |
|---|---|---|---:|---:|---:|---:|---:|---|---|
| 01 | `job_3fe3fb74498a483c` | 内容研究 | 57.2 分 | 6 | 6 | 46 | 17 | 有 | 部分有效，样本边界错误，提前停止 |
| 02 | `job_99dc96b69def4657` | 分子项目 + benchmark | 106.9 分 | 10 | 7 | 76 | 28 | 有 | benchmark 有效，后续生成探索混有空转和失败 |
| 03 | `job_8170b9393d974b8e` | IL33 再分析 | 31.4 分 | 2 | 2 | 28 | 12 | 有 | 有替代指标产物，但结论超出证据 |
| 04 | `job_73b723cefc8c42fb` | 主动学习 | 0.3 分 | 0 | 0 | 2 | 3 | 无 | 失败，未形成 source-bound claim |
| 05 | `job_327393a2963f4796` | 自进化 | 1.1 分 | 0 | 0 | 0 | 3 | 有 | `no_candidate`，没有真实实验 |

`evaluation.json` 仍无法得到 token 总量。调用账本记录了 call 数、模型、purpose 和 thinking，但汇总器得到的 `total_tokens=0`，所以成本门和 action-token 比例无法裁决。

## 01：真实迭代存在，但研究对象和停止逻辑不合格

01 完成 6 轮，生成评分基线、候选列表、细粒度矩阵和文献计量代理产物。它确实依据前一轮结果改变方案：启发式评分 → 段落结构 → LLM 语义路线 → 无 API 条件下的代理指标 → Markdown 结构特征。这比旧版本反复改写同一动作有明显改善。

问题是样本选择没有保证研究对象有效。候选集合混入 `project_brief.md`、`src_00.md` 等项目文件或来源缓存，并非冻结的科研论文集合。系统最后发现 `papers` 目录为空，却仍把前五轮称为“高质量科研/AI 内容识别”实验。它真正证明的是这些本地文本能被启发式规则拉开分数，不能证明方法能识别高质量科研内容。

第 4 轮称环境缺少 LLM API key，也暴露执行层没有使用 Partner 已配置的 Qwen 服务，而是临时脚本寻找 OpenAI/Anthropic 环境变量。主动学习下载 0 个来源并失败，后续没有消费 handoff。57 分钟后以数据入口枯竭停止；这次提前停止有事实依据，但没有先尝试索引中的其他合格来源或修复输入集合。

PDF 比过去更像研究报告，包含两张真实数据图和 Event/Flow 附录。正文没有解释样本为何是有效科研内容，导致图表可读但外部有效性不足。QQ 消息仍暴露内部绝对路径、bytes 和“第 N/31 步”，信息密度尚可，表达仍偏运行日志。

## 02：本轮最有价值，但长期运行仍不稳

02 的 `pk_target_feature_v1` benchmark 完整通过：

- baseline RMSE：0.788910；
- candidate RMSE：0.688077；
- 改善：0.100833；
- 95% bootstrap CI：[0.093120, 0.109059]；
- 配对样本：30,056；
- target-group split、预测集合一致性、防泄漏和预算护栏通过。

这部分是本轮最可靠的证据。随后项目轮定位了生成乱码、SELFIES/vocab mismatch、片段库可用但缺少连接规则、字符级 VAE 模式崩溃以及 tokenizer 逆映射问题。第 6、7、9、10 轮留下了真实 JSON 产物，说明系统能够从失败转向替代路线。

同时存在五个严重问题：

1. 主动学习触发两次，均没有读取来源、没有 handoff，最终 `learned_not_consumed`。
2. 第 5 轮只有计划失败；第 8 轮 action 超时。系统把后续诊断继续跑下去，但没有形成针对超时机制的有效自修复。
3. 中途轮次曾在 JSON 投影中出现 completed 却缺字段；最终统一叙事修正为 7 个 verified、2 个 failed，说明中间态与最终态口径仍会漂移。
4. 专门自进化选中了 action timeout，但没有 frozen experiment，最终 `inconclusive`、`production_effective=false`。
5. PDF Flow 的 `message_critic` 再次触发 45 秒硬超时，三渠道共享事实版本核验失败；尽管 PDF 文件后来存在，`completion.json` 的 `pdf_delivery` 为空，QQ 只收到最终文本，没有 PDF 附件 ACK。

PDF 的 benchmark 图和主要数值清楚，但研究协议区写成“没有收到可恢复的原始研究问题”，与 Job 中完整请求矛盾。报告把 tokenizer/vocab mismatch 写成根本原因，证据支持工程异常，却不足以证明唯一根因。

## 03：替代路线有价值，但统一事实模型产生科学过度结论

03 第一轮轨迹读取失败，输出全零窗口表；第二轮改用已有 pair occupancy / strength 文件，生成残基对接触指标表和图。这证明“原路径失败后选择可执行替代路径”的能力有所改善。

但第二轮 CSV 明确写着：

- `continuous_max_duration_frames=N/A`；
- `continuous_mean_duration_frames=N/A`；
- 原始轨迹没有重处理；
- atom contact count 只是稳定性代理。

RunNarrative 却声称完成“游程分析”、排除了高频瞬态假象并巩固稳定性结论；PDF 标题进一步写成“假象排除”。这是关键事实矛盾。报告正文虽写出 N/A 和代理局限，标题、结论和 QQ 最终消息仍把“高占有率/接触强度”推成“支持结合稳定性”。事实审查没有阻止跨指标推断。

主动学习读取 MDAnalysis 文档并生成 handoff，下一轮被标成 consumed，但 matched comparison 不完整，最终正确标记 `consumed_not_improved`。31 分钟后因 duplicate next action 停止，尚未穷尽修复轨迹格式、静态结构分析和其他统计口径。

## 04：主动学习链仍未跑通

04 最终正确进入 `learning_improvement_cycle`，`local_read` 实际读取三个本地 Markdown 来源，并记录 42,855 token 的一次 Qwen 调用。但这三个来源都已在阅读账本出现，`novel_source_count=0`。Event 仍继续进入 `local_compare`，模型修复后仍没有生成带来源绑定的 claim，于是 fail-closed：`ValueError: no source-bound claim`。

正确行为应是以下二选一：

1. 在索引中继续选择未读且与知识缺口相关的来源；
2. 明确结算“无新来源”，生成可审计的 no-learning 结果，而不是让整个 Job 因结构字段缺失失败。

本轮没有 handoff、matched comparison、想法记录、RunNarrative 或 PDF。04 是直接失败。

## 05：自进化发现器没有看到刚发生的真实问题

05 的根 Flow、消息和 PDF 都完成，但自进化效果为零。它只探测最近五个 Job，其中包含尚未启动的 04 和 05 自己；两个 `events.jsonl` 探针均只读前 24,001 bytes 且 `truncated=true`，没有检测到 typed anomaly。`opportunity_assess` 因此返回“no reproducible Partner mechanism defect”，没有候选、reproducer、baseline、candidate 或测试。

这与当时实际状态明显冲突：队列已经出现 dispatched 饥饿，04 首次路由错误，旧任务还存在 timeout、事实矛盾和空学习。`recall` 虽读取到 14 个历史 opportunity，但 `opportunity_assess` 没有把 recall 候选和本轮 probe 合并，导致“记得有问题，却在选择阶段看不见”。

`iterate_more` 在 deadline 尚余 10,718 秒时直接写 `phase=done`。这证明专用 self-improvement Flow 的 deadline 目前只是记录字段，不是持续控制器。PDF 诚实说明没有实验，但内容只是一页 no-candidate 模板，无法回答“为何没发现问题”。

## 消息与报告总体评价

消息已做到开始、轮次结算、阻塞、最终文本和多数报告附件的真实 QQ 投递。01/03 的 PDF 均有 HTTP 200 平台 ACK；02 PDF 生成但附件 ACK 缺失；04 无 PDF；05 PDF 已发送。

仍不符合预期的地方：

- 中间消息大量出现内部绝对路径、bytes、`第 N/31 步` 和 Event 名称；
- 01/03 的最终消息把代理证据说得过强；
- 04 只告诉用户结构化错误，没有解释读了哪些来源、为何没有新来源以及如何恢复；
- 05 报告没有展示所读日志、候选为何被拒绝和 deadline 为何提前结束；
- PDF 仍可能出现标题强于正文证据、原始研究问题丢失、统一事实版本核验失败。

## 本轮确认的系统性问题

按优先级排序：

1. **长期运行语义未实现**：`until_deadline` 对 project、learning、self-improvement 三种 Flow 的含义不一致；专用改进 Flow 只做一轮。
2. **停止条件过早**：当前候选无效或当前来源用尽会结束整个三小时任务，没有回到问题图选择不同未解决节点。
3. **主动学习缺乏新来源恢复**：`novel_source_count=0` 后仍把旧来源传给 compare，随后因没有 source-bound claim 失败。
4. **自进化候选发现割裂**：recall 的历史机会、实时 probe 和 typed anomaly 没有进入同一个排序器；近期选择偏向自己和未启动 Job。
5. **事实模型仍可越过证据边界**：03 把代理接触指标写成游程/稳定性结论，标题和最终消息未被审查挡住。
6. **业务输入有效性不足**：01 对任意 Markdown 评分，却把结果外推为科研内容质量。
7. **执行环境适配不统一**：项目动作自行寻找 OpenAI/Anthropic key，没有复用 Partner 的 Qwen 模型配置。
8. **调度公平性不足**：按瞬时负载缩容会在验收启动后将 worker 降到 1；旧 Job 的 Event 边界重入导致新 Job 饥饿。
9. **最终交付仍受短 LLM 超时影响**：02 的 message critic 45 秒超时使 PDF ACK 和三渠道一致性失败。
10. **Token 汇总仍不可验收**：单 Event 有真实 prompt/completion token，运行级 evaluator 却汇总为 0。
11. **路由 API 契约曾依赖隐式 scope**：本轮已修复并加回归，但旧调用方和文档仍需统一。
12. **效果 evaluator 仍偏结构存在性**：03 有真实文件便通过 `real_evidence`，没有检测 CSV 的 N/A 与叙事“完成游程分析”的矛盾。

## 下一阶段必须先完成的修改

在再次长测前，应先做 20–30 分钟的三项定向验收：

1. 给所有 long-running Flow 引入统一 `LongRunController` Event：维护 deadline、问题图、已尝试动作签名、连续低信息计数、候选队列和收尾预算。只有 deadline、用户取消、资源硬阻塞或问题图可证明为空时才能终结根 Job。
2. 主动学习把 `novel_source_count=0` 作为重新选源信号；限定最大重选次数，最后生成 no-new-source Settlement，而不是抛异常。`local_compare` 必须消费 `local_read` 的 source-bound claims；没有 claim 时退回 source extraction。
3. 自进化把 recall、当前运行异常、失败签名和报告事实矛盾合并排序；排除当前 Job 自己和尚未开始的 Job；读取日志尾部与结构化异常索引，不能只读截断前缀。
4. 增加跨产物事实裁决：机器检查“原始字段为 N/A/failed/unknown”时，标题、结论和消息不得出现“验证、排除、支持稳定”等强结论。
5. 为研究输入增加 corpus eligibility Event；01 这类任务必须先冻结“什么算论文/科研内容”，再评分。
6. 项目动作统一通过模型服务适配器调用配置中的 Qwen，不允许临时脚本自行寻找不相关的 API key。
7. 调度器加入最长等待时间、公平队列和 acceptance 固定并发槽；运行中的验收不得按自身负载反向缩掉必要 worker。
8. 报告与消息 critic 使用可降级的确定性事实模板；到 deadline 时不能让 45 秒 LLM 超时破坏已生成 PDF 的 ACK 链。
9. 修复 token 聚合，按 Job 汇总每个 model call receipt，并报告有效证据/100k token、失败调用占比和重复 prompt 比例。
10. Expected Effect evaluator 增加语义矛盾门、运行时长合同门、learning/self-evolution deadline 消费门和输入集合有效性门。

只有 04 能完成 source → claim → handoff → downstream matched comparison，05 能从真实故障生成 reproducer → baseline/candidate → reject/promote，且项目 Flow 不再用空轮或代理指标制造强结论后，才值得再次做五实例三小时复验。
