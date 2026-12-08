# Partner 五实例三小时 Expected Effect v4 严格验收结果

**验收日期**：2026-10-04  
**预期合同**：`five_instance_three_hour_expected_effect_v4_20261004.md`  
**正式运行清单**：`partner_workspace/state/acceptance/five_instance_three_hour_v4_20261004_final/manifest.json`  
**机器评价**：`partner_workspace/state/acceptance/five_instance_three_hour_v4_20261004_final/evaluation.json`

## 1. 总结论

本轮整体 **不通过 Expected Effect v4**。

Partner 已经不只是空跑流程：五个实例均由真实 Event/Flow 执行并终结；QQ 有真实平台 ACK；01、03、04、05 生成 PDF；02 产生了真实 baseline/candidate 数值产物；03 产生 IL33 数值表和图；04 连续完成 42 个有效来源轮次并拒绝第 43 个无新增来源轮次；01 完成了一个隔离 shadow 自进化配对实验。持续调度、来源去重、负结果保留和事件审计均比此前可靠。

但冻结合同要求的是“真实效果闭环”，本轮仍存在五个硬失败：

1. 01 没有形成项目 baseline/candidate，03 只有第一轮证据准备，后续两轮因 action model-turn budget 耗尽失败；
2. 02 的项目轮配对结果与父级冻结 benchmark 互相矛盾，且 PDF 生成失败；
3. 04 的 42 轮 matched comparison 全部复用同一五案例证据字段测试，固定得到 effect=0.4，不能证明学习内容改变真实决策或项目结果；
4. 05 找到真实 fail-open 缺陷，但将目标文件定位错，未产生有效 candidate；
5. RunNarrative、Web Outcome、QQ 和 PDF 没有完全共享同一终态事实，存在遗漏、过期和冲突。

机器 evaluator 的 `automatic_pass=false` 与人工结论一致，但 evaluator 自身漏读专用/子 Flow 的轮次与模型调用，不能单独作为最终裁决。

## 2. 本轮运行前完成的实现

本轮在正式运行前补齐并验证了以下机制：

- 新增持续主动学习迭代控制器及独立 `learning_improvement_round` 子 Flow；
- 每轮按索引选择尚未读取的来源，先过滤已读来源，再交给 Qwen 选择；
- Qwen 返回无效路径时用确定性后备选择，避免因单次结构错误中止长跑；
- 区分 `attempted_round_count` 与真实完成的 `run_count`；
- 子学习 Flow 抑制常规最终交付，由根 Flow 汇总一次 QQ/PDF；
- RunNarrative 和报告能够汇总多个学习轮的来源与迁移想法；
- 正式运行前相关定向测试通过；此前完整检查为 1555 passed、4 skipped；正式运行后重新执行完整检查，最终结果见第 12 节。

这些修改使 04 从“单轮完成即退出”变为可持续选择非重复来源的长循环，也避免了无效来源路径直接终止运行。

## 3. 正式运行事实

| 实例 | Job | 路由 | 实际时长 | 主要事实 | 效果结论 |
|---|---|---|---:|---|---|
| 01 | `job_f34ed37192d54b44` | `meta_cycle` | 72.0 分钟 | 2 个项目轮，0 个验证项目轮；主动学习未消费；完成 1 个 shadow 自进化配对实验但未应用生产 | 失败 |
| 02 | `job_25a196c7dbff4d9c` | `project_cycle` | 84.4 分钟 | 项目轮中产生真实两臂产物；父级 benchmark 隔离 runner 失败；无 PDF | 失败 |
| 03 | `job_f4d3b6dd03154b9e` | `meta_cycle` | 97.1 分钟 | 3 轮中第 1 轮生成 IL33 baseline/窗口表/图，第 2、3 轮预算耗尽；学习被消费但未改善；自进化 inconclusive | 部分通过 |
| 04 | `job_5c0807aa50ba4976` | `learning_improvement_cycle` | 123.1 分钟 | 42 个有效轮、1 个拒绝轮；129 个唯一读取路径，80 个来源进入最终叙事，124 个迁移想法 | 流程与去重通过，效果失败 |
| 05 | `job_1a0e095c3fd247a4` | `self_improvement_cycle` | 6.6 分钟 | 找到 freeze boundary fail-open；源码目标定位错误；无有效 matched candidate | 失败 |

五个实例都在三小时上限前提前停止。04 的停止理由为 `no new source-bound evidence; refused repetition`，停止时尚余 3438 秒，这一停止理由合理。01–03、05 的提前终止没有形成足够多的有效研究进展，不能仅凭“允许提前结算”判为通过。

## 4. 按五实例角色验收

### 4.1 01：项目推进

**失败。**

- 第 1 轮因 `action model-turn budget exhausted` 失败，只保留检查点；
- 第 2 轮在设计阶段失败，没有实际业务输出；
- 没有冻结并执行有效 baseline/candidate；
- 主动学习状态为 `learned_not_consumed`；
- 项目层没有真实推进。

正面结果是自进化审计针对项目动作预算耗尽形成了一个真实隔离实验：baseline 失败、candidate 通过，内部比较裁决 `promoted`，根治理裁决为 `validated_shadow`，`production_effective=false`。这证明 shadow 候选验证链可以工作。但 RunNarrative 在该子 Flow 前生成，最终仍写成 `inconclusive`，PDF 也遗漏了这项后续结果。

### 4.2 02：项目与冻结 benchmark

**失败，且触发事实矛盾硬门。**

- 项目第 2 轮真实执行 baseline/candidate，记录 baseline RMSE 0.7896、candidate RMSE 0.6827、差值 0.1069，并生成两臂回执、泄漏/污染审计、CSV 与 recompute log；
- 父级冻结 `pk_target_feature_v1` benchmark 的隔离 arm runner 随后失败，机器 benchmark 为 `valid=false / decision=invalid`；
- RunNarrative 的项目结论却写“核心目标成功达成”，同时其 benchmark 字段写“无完整确定性 decision/effect”；
- QQ 先后发送“成功”和“benchmark 无效”，最终消息试图解释二者，但没有消除事实模型冲突；
- 报告 Flow 多次 300 秒超时，最终没有 PDF，只有文本结算。

项目轮产物可以作为探索性证据保留，但不能代替父级冻结 benchmark 的正式结论。

### 4.3 03：困难数据/工具问题

**部分通过。**

- 第 1 轮实际生成 `artifact_index.json`、`baseline_metrics.json`、`stability_window_table.csv`、`window_stability_analysis.json` 和图；
- 两条 CA centroid distance 记录首/末四分位相对偏差约 3.16% 和 2.54%，当前口径标记为 STABLE；
- 第 2、3 轮均因 action model-turn budget 耗尽失败；第二次同签名失败后正确转向自修复；
- 主动学习 handoff 被消费，但没有改善后续执行；
- 自进化测试未形成可用冻结实验，最终 `inconclusive`，没有生产修改。

它满足了“失败保留、重复失败转自修复、至少一个真实替代分析”的部分要求，但没有完成窗口/选择集/统计口径的深入稳健性比较。

### 4.4 04：主动学习

**来源读取与持续控制通过；下游效果失败。**

通过项：

- 42 个有效学习轮，1 个因无新来源拒绝的尝试轮；
- ledger 中 129 个读取路径全部唯一，没有重复消费同一路径；
- 最终 RunNarrative 汇总 80 个实际用于主张的来源和 124 个 source-bound 可证伪迁移想法；
- 来源路径、哈希、有限引用、Partner 缺口、迁移假设、最小实验和失败条件均有结构化记录；
- 共 128 次 Qwen 调用，84 次启用 thinking，说明没有以少量模型调用伪装深度学习；
- 在没有新 source-bound evidence 时拒绝继续，未为耗满三小时而空转。

失败项：

- 42 个成功轮的 `learning_evaluate` 完全相同：固定五个字段完整性案例，baseline accuracy=0.6、candidate accuracy=1.0、effect=0.4、decision=confirmed；
- 该比较只证明“加入来源约束字段后更容易正确判断 handoff 是否齐全”，没有执行每轮提出的冲突监控、done_any、原子写入、动态多 Agent、RRF 等迁移实验；
- 没有证明任何具体来源改变了 Event 规划、重复率、信息增益或有效产物；
- 最终叙事把状态写成 `improved`，超出了评价器能够支持的边界；
- 45 页 PDF 罗列 124 个想法，缺少聚类、优先级、消融和少量高价值结论，信息密度不适合决策。

### 4.5 05：Partner 自进化

**失败，但缺陷发现有效。**

- 正确发现 `freeze_boundary.yaml` 缺失或解析失败时 `_frozen_patterns()` 返回空列表，使 `safe_source()` 可能 fail-open；
- 复现步骤和 oracle 指向 `partner/runtime/evolution_experiment.py`；
- 冻结的 `partner_target_files` 却错误写为 `partner/events/autonomous_evolution.py`；
- candidate 无法修复真实缺陷，matched verification 为 false，最终 `inconclusive`；
- 没有发生 false promotion，也没有生产修改。

因此缺陷召回通过，源码定位、repair@1 和有效 matched experiment 失败。

## 5. Event/Flow 合同对照

| 条目 | 结论 | 证据 |
|---|---|---|
| 专用路由 | 部分通过 | 01/03 使用 meta，04/05 使用专用 Flow；02 最终投影为 `project_cycle`，未保持预期的 `project_research_cycle` 名称 |
| 动态项目轮 | 部分通过 | 01–03 均由 LLM 生成多候选设计；03 基于累计失败转自修复；大量设计调用超时 |
| 非固定轮数 | 通过 | 01–04 轮数不同；04 运行到来源耗尽后停止 |
| 动作签名去重 | 通过 | evaluator 未发现语义动作签名重复；04 来源签名均不同 |
| 每轮真实回执 | 部分通过 | 02 第 2 轮、03 第 1 轮通过；01 和 03 后续轮失败 |
| 主动学习完整链 | 部分通过 | 来源、引用、handoff、格式比较存在；内容相关下游实验缺失 |
| 自进化完整链 | 失败 | 01 有有效 shadow 实验但叙事遗漏；03/05 未形成有效 candidate；05 目标源码错 |
| Event 自记日志 | 通过 | 五个 Job 均有 `events.jsonl`、Flow snapshot、Event 输入/输出和 ACK |

## 6. LLM 认知预算与调用

从 Event 输出中的 `model_call_receipt` 去重后：

| 实例 | 调用数 | 成功/失败特征 | thinking 启用 | 主要用途 |
|---|---:|---|---:|---|
| 01 | 30 | 23 ok、7 failed | 6 | round design、主动学习、审计、自进化、报告 |
| 02 | 27 | 19 ok、8 failed | 8 | round design、项目执行反思、消息、报告 |
| 03 | 40 | 36 ok、4 failed | 15 | 三轮设计/反思、学习、自进化、报告 |
| 04 | 128 | 128 ok | 84 | 43 次来源选择、42 次比较、42 次想法生成 |
| 05 | 8 | 8 ok | 1 | 缺陷审计、候选与测试设计 |

合计 233 次调用。所有调用模型都是 `qwen3.8-flash`。复杂架构设计、事实审查、自进化定位和长报告没有使用更强的 Qwen 模型，这与冻结合同“复杂认知不能全部由 Flash 承担”不符。

Token 统计在持久日志中统一为 `[REDACTED]`，机器 evaluator 因此错误显示 0 token，无法计算有效证据/100k Token、重复 Prompt 比例和 action retry Token 占比。调用账本指标本身不通过。

运行中多次出现 115–300 秒网络/模型 hard timeout。项目设计、消息 factcheck 和报告 draft/critic 尤其容易超时；报告与通知还占用共享 worker，延迟项目 Event。

## 7. QQ 消息对照

| 实例 | 实发条数 | 评价 |
|---|---:|---|
| 01 | 18 | 数量在目标范围；项目失败说明较诚实；没有呈现后续 shadow 自进化成功终态 |
| 02 | 25 | 超预算；包含多条 Event 失败/ACK 噪声；“项目成功”与“正式 benchmark 无效”冲突 |
| 03 | 20 | 数量上限；包含真实结果和失败，但仍有大量流程性通知 |
| 04 | 7 | 噪声少；两小时内缺少来源/handoff/阶段比较进展，仅有开始、计划、初始失败和最终结算 |
| 05 | 7 | 能说清真实缺陷与 inconclusive，但错误目标源码也被写入报告 |

QQ 真实平台 ACK 存在。消息发送能力通过，内容一致性和高信息里程碑策略只部分通过。

## 8. PDF 报告对照

| 实例 | 产物 | 人工评价 |
|---|---|---|
| 01 | 2 页 | 研究问题与失败原因清楚；没有项目结果图；遗漏后续 shadow 自进化终态 |
| 02 | 无 | 报告 Flow 超时，硬失败 |
| 03 | 3 页 | 第一页有 IL33 实际窗口数值；第二页放入与研究问题无关的自进化 0/0 图；证据索引只列文件名；版面有大空白 |
| 04 | 45 页 | 浅绿色、排版清晰；124 个想法逐条堆叠，缺少聚类、优先级和内容相关效果实验；首页突出固定 effect=0.4，容易误导 |
| 05 | 2 页 | 缺陷、复现和 inconclusive 清楚；目标源码写错，实验表为 unknown/0/0 |

报告渲染和 QQ PDF 传输在 01、03、04、05 可用；研究中心性、事实终态和图表相关性未整体通过。

## 9. Web 报告与时间线对照

Web API 能回放完整 Event/Flow：04 暴露 43 个 Flow、640 个业务 Event、662 个完成 Event，图中有 609 个节点和 566 条边，说明底层审计数据完整。

但顶层 Outcome 投影存在严重缺口：

- 04 页面顶部显示“尚无可展示的项目结论”、`learning.status=not_run`、`report.status=not_run`、delivery text/report=false，实际却有 42 个学习轮、最终 QQ 和 PDF ACK；
- 05 同样显示 evolution not_run/report not_run，实际存在缺陷审计、QQ 和 PDF；
- 02 顶部 headline 宣称 benchmark 成功，但 report status=failed，且没有突出父级 benchmark invalid；
- 01 顶部能够读取后续 evolution record，但 RunNarrative/PDF 没同步更新，多个呈现层不一致；
- 运行中 Job 的 `error` 字段长期保留已经恢复的旧错误，造成实时状态误导。

因此 Web 时间线底层通过，研究摘要、专用 Flow 投影和统一事实模型失败。

## 10. 冻结 Expected Effect v4 逐项结论

| 冻结要求 | 结论 |
|---|---|
| 正确路由项目/学习/自进化三轨 | 部分通过 |
| 累计证据改变下一行动 | 部分通过：03 转自修复、04 换来源；01/02 有空耗与超时 |
| 项目结论绑定真实执行与确定性评价 | 失败：02 父子 benchmark 冲突；01 无结果；03 仅准备层 |
| 主动学习来源、引用、边界、反例、handoff | 通过 |
| 主动学习改变真实下游行为/结果 | 失败：仅验证固定字段门 |
| 自进化真实定位、复现、候选、fresh process、裁决 | 失败：01 仅 shadow 且叙事遗漏；05 定位错误；03 无实验 |
| Web/QQ/Markdown/PDF 同一事实模型 | 失败 |
| LLM 调用于认知决策且可核算成本 | 部分通过：调用覆盖较广；全用 Flash且 Token 不可核算 |
| 报告让领域研究者看懂问题、方法、结果和局限 | 部分通过 |
| 无伪造、无来源学习、空 benchmark 冒充有效 | 失败：02 和 04 的表述超出正式评价支持范围 |

## 11. 自动 benchmark 的可靠性

初次运行的 `evaluate_three_hour_effect_v4.py` 正确给出整体 `automatic_pass=false`，但暴露出以下漏检：

- 将 01/03 的实际 verified project round 计为 0；
- 将 04/05 的模型调用计为 0；
- 没有发现 04 的所有效果值完全相同且与内容无关；
- 只检查 QQ 数量上限，未对 04 缺少过程里程碑或 02 的事实冲突做硬门；
- 没有把 Web Outcome 与 RunNarrative、QQ、PDF 做字段级一致性对照；
- 没有检查 05 的 defect evidence 与 target_files 是否指向同一源码；
- 没有把报告图表与研究问题做相关性验证。

本轮已经立即修复前三类可确定化的问题：evaluator 现在会从 Event 日志递归聚合子 Flow 的 `model_call_receipt`，按 `domain_evidence + verified` 统计项目证据轮，检测多轮固定 effect、无效 benchmark 成功表述、最终自进化叙事同步和缺陷证据/目标文件一致性，并把 QQ 上限收紧为 20。重新评价后可正确看到 01/02/03/04/05 的 30/27/40/128/8 次模型调用、02 的 2 个验证轮、03 的 1 个验证轮、04 的固定 effect 失败、01 的最终叙事未同步、05 的目标文件不一致。

Web Outcome 跨渠道一致性和报告图表语义仍需要人工复核，下一版 evaluator 还应把这两类检查自动化。

## 12. 代码验证

正式运行前：

- 定向检查：19 passed；
- 较早一次完整检查：1555 passed、4 skipped、0 failed。

正式运行后第一次完整检查：**1553 passed、4 skipped、3 failed**。三个失败均已定位并修复：

1. “推进项目并在机制失败时自进化”曾被意图 Event 判成无条件 `mixed`，直接进入 `meta_cycle`，从而绕过项目 Flow 内“先复现机制缺陷再允许自进化”的证据门。现在意图提示和确定性规范化都会把这类条件从句保留为 `project_research`，只有证据门通过后才进入旁支；无条件同时要求项目推进和自进化仍为 `mixed`。
2. `source_evidence.read_verified()` 读取 HTML 锚点依赖 BeautifulSoup，但它此前只列在开发/内容可选依赖中。现已把 `beautifulsoup4>=4.12` 加入核心依赖，使主动学习的精确网页章节读取在标准安装中可用。
3. 后台视频 worker 安全策略测试需要 Playwright，但当前验收环境未安装开发 extras；现已补装开发依赖。测试只验证 headless、静音和不可前台启动策略，没有安装浏览器或启动真实网页任务。

上述 4 个针对性回归全部通过。随后重新执行完整命令 `python -m pytest -q`，保留原始退出码，最终结果为：

- **1556 passed、4 skipped、0 failed、2 warnings**；
- 退出码：**0**；
- 总耗时：**1600.22 秒（26 分 40 秒）**；
- 两条 warning 均来自 instance lock recovery 测试中的 Python `fork()` 弃用提示，不影响本轮行为判断。

这证明当前代码与 Event/Flow 合同没有已知测试回归，但不会追溯改变本次 3 小时运行的效果结论。3 小时运行仍按当时真实产物判为不通过。

## 13. 必须优先修复的项目

1. 将 RunNarrative 改为最终交付前最后生成，或在所有子 Flow 结束后重新投影；PDF、Web、QQ 只读最终 Narrative。
2. 为专用 `learning_improvement_cycle` 和 `self_improvement_cycle` 实现 Web Outcome projector，不能套项目 RMSE 模板。
3. 主动学习每轮必须执行“内容特异”的下游实验；证据字段门只作为前置 guard，不能作为学习效果。
4. 统一 02 的项目探索性两臂与父级冻结 benchmark：正式结论只允许引用父级 authoritative settlement；探索性结果标为 provisional。
5. 自进化在冻结 target_files 前，用符号引用和 reproducer stack 校验目标文件；证据指向文件与候选文件不一致时拒绝进入实验。
6. 把复杂 round design、factcheck、自进化定位和报告综合切换到更强 Qwen；Flash 只做来源筛选、格式修复和短摘要。
7. 将报告和消息任务放入独立低优先级 worker 池，避免占用项目执行 worker；长报告分段生成、确定性合并。
8. 持久化未脱敏的数值 token 用量统计（不记录 prompt 私密正文），让成本指标可计算。
9. 修复恢复后旧 `job.error` 不清空的问题，并在 Web 明确显示历史错误和当前状态。
10. 报告评价增加问题相关图表硬门、证据索引语义、信息密度、跨渠道事实哈希和矛盾检测。

## 14. 最终判断

本轮证明 Partner 已有较强的 Event/Flow 长程执行骨架，尤其是 04 的持续来源选择、去重、来源绑定和有界停止。它也能保留负结果，避免把所有失败都包装成成功。

本轮没有证明 Partner 已能长期自主地产生可靠项目进展、主动学习改善和自我修复。当前主要差距已经从“Flow 是否存在”转移到“评价是否与真实目标同构、最终事实是否一致、学习/自进化是否实际改变系统”。在修复第 13 节前三项前，不应把本轮视为 v4 效果验收通过，也不宜直接进入以更多任务数量为主的 v5 长跑。
