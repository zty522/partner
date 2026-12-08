# Sprint 32：项目认知链与长期伙伴行为

状态：Implemented；本地、在线 canary 与单项目生产连续窗口通过，长期成熟度继续观察  
日期：2026-09-11

## 总目标

把 Partner 从“可靠执行一个 Event 的系统”推进为“能够承接项目认识、引用经验、提出可证伪动作、根据终态改变下一步，并向用户讲清项目故事的长期认知伙伴”。

## 十个可验收目标

1. **项目情境**：每次选择前必须读取项目目标、最新 Receipt、未决问题和近期真实终态。
2. **证据化记忆**：进入推理的记忆都有 `receipt:/trajectory:/cognition:/habit:` 来源 ID；模型只能声明实际载入的记忆影响了选择。
3. **习惯边界**：用户习惯影响语言、交付和工作方式，不能冒充科学事实或业务因果。
4. **多角色推理**：高熵项目动作使用事实重建、受控联想、反方攻击、候选发明、最终综合五个独立 LLM 角色；真实终态再用证据审计、信念修订两个角色。
5. **动作发明**：LLM 可提出 Event Candidate；执行仍需命中白名单 Event、类型化参数、测量合同和风险边界。
6. **终态反思**：真实项目终态后增加独立 LLM 反思，区分负业务实验、知识缺口、环境错误和 Partner 机制错误。
7. **信念修订**：反思必须输出支持、否定、修订和未知，并引用真实 Selection、Receipt、trajectory。
8. **行动承接**：上一轮反思推荐的、仍然合规的 arm 必须在下一轮被实际消费一次；不能只写“下一步”。
9. **反停滞**：重复结果不能刷进展；应转向新的可证伪问题、外部学习或受限自进化，无法产生信息增量时停止。
10. **项目叙事**：用户看到的是“原问题—做了什么—发现什么—认识如何变化—下一步为何改变”，而不是内部 Event/账本流水。

## 预期可见效果

- 02 连续轮次中，第二轮 Selection 能指出并引用第一轮 cognition/Receipt/trajectory，且实际动作发生变化。
- 负 Candidate 被记为有效实验，不触发无关 Partner 自进化；下一轮围绕被否定的假设转向。
- 每轮至少五次选择期 LLM 调用；领域假设另算，真实终态后再有证据审计和信念修订。模型调用失败时诚实降级，不制造“已反思”。
- cognition 使用追加式哈希链；历史 Receipt/trajectory 不改写。
- Studio、TUI、QQ 的项目层摘要优先呈现项目叙事；外部学习和系统改进仍使用不同系列标签。
- 同一安全、确定性、无信息增量的动作不会连续执行。

## 验收门

### A. 结构门

- cognition ledger hash chain 通过。
- memory 引用必须属于本轮实际 context。
- 推荐 arm 只能来自已审议且仍满足硬门的动作集合。
- 推荐只消费一次，不能成为新的永久固定流程。

### B. 匹配测试

冻结同一项目快照：baseline 不提供 cognition handoff；candidate 提供上一轮 belief/memory。要求 candidate 的下一动作能引用上一轮证据并转向，baseline 不能伪造该引用。

### C. 真实 02 项目

按单实例、单 WorkItem 恢复：至少完成“选择—真实实验—Receipt—终态反思—下一选择”两轮承接。只有两轮均有真实产物、机器指标、认知引用和明确转向，才算项目认知链通过；业务指标不要求强行变好，负实验允许通过。

## 不作为完成证据

- 新增 Event 数量、PDF 数量、token 消耗、服务在线时间。
- LLM 写了很长的反思但没有引用真实记忆。
- 报告里写了下一步但没有 Selection/WorkItem 消费记录。
- 只改文案，没有改变下一轮实际动作。

## 2026-09-11 实现结果

- 新增 `partner/governance/project_cognition.py`。它在动作选择前合并 ProjectState、最新 Receipt、同项目已验证 trajectory、最近 belief revision、习惯约束和需重验的成长记录；每条可引用记忆都有稳定 ID。
- 习惯、成长与经验没有被删掉：习惯只决定语言、PDF 等合作方式；成长记录只能提示“可能具备某能力”，不能替代本轮验证；Receipt/trajectory/cognition 才能改变业务判断。
- 项目选择执行事实重建、受控联想、反方攻击、候选发明、最终综合五角色审议；终态拆为独立证据审计和信念修订。综合必须说明引用了哪条记忆、该记忆怎样改变动作、当前问题和面向用户的项目叙事。
- cognition 使用每项目独立的 append-only hash chain。模型虚构的 memory ID 会被过滤；终态推荐只能来自本轮实际审议的 arm，并且只消费一次。
- WorkItem 形成已验证终态后，反思会投影独立的 `project.belief_revised` Summary；它不冒充业务增量、主动学习或 Partner 自进化。
- 项目参数和 Event 结果携带 cognition 摘要。02 的领域报告新增“本轮为何这样推进”，三端完成消息优先讲项目认识，不再只列 Event 和文件。
- 分子动作池新增 `molecular_llm_greedy_dsl`：LLM 可发明四个有界参数组成新的确定性贪心策略。该 DSL 不能执行任意代码、不能改变数据/预算/验收口径；非法输出失败关闭。

## 验收结果

最新离线结构验收：`state/project_cognition_acceptance/20260911_011713/project_cognition_acceptance.json`。  
最新在线 canary：`state/project_cognition_acceptance/20260911_011749/project_cognition_acceptance.json`。

- 两轮都真实运行 RDKit 分子计算、逐行 CSV、机器 JSON、结构图、对照图和 PDF；不是文字 fixture。
- 离线结构验收使用冻结模型输出，证明编排与约束；在线 canary 在用户授权后真实调用 MiniMax，20 次尝试中 19 次成功、1 次网络读超时，实际消耗 prompt `57,363`、completion `56,561`、合计 `113,924` tokens。
- 第一轮 Pareto：骨架差 `0`、QED 差 `-0.000688`、指纹多样性差 `-0.006579`，候选被否证。
- 第一轮 belief revision 被下一 Selection 实际消费，第二轮没有重复 Pareto，而是执行新 `LLM 受限贪心策略`。
- 第二轮 DSL 参数为 `0.65/0.35/0.30/0.18`；骨架差 `0`、QED 差 `+0.001833`、指纹多样性差 `-0.014911`，仍被否证，未晋升。
- 首次在线运行 `20260911_010345` 虽用了 `97,837` tokens 仍失败：低输出上限截断最终 JSON、修复 prompt 混淆角色、负实验被错误标 `business_progress=true`。这些问题没有绕过，随后提高认知预算、按角色校验/修复，并修正负实验语义。
- 修复后的在线 canary 十门全部通过：第一轮 MaxMin 指纹多样性 `+0.030454`，未过 `+0.05` 门；belief revision 使第二轮实际转向 Pareto，其指纹多样性 `-0.006579`，再次被否证。项目认识发生变化，但没有伪造业务提升。
- Candidate 建议会写入受限评估且 `executable_this_turn=false`。同时修复同 Event 多 arm 时错误使用 OR 匹配的问题；`event_type+arm_id` 现在必须共同命中。全仓回归 `1106 passed, 2 warnings`。

## 诚实边界与下一进入门

本 Sprint 已证明“记忆证据进入在线推理 → 真实结果经独立审计修订认识 → 下一轮改变动作 → 新策略接受机器否证”，也证明 token 有按角色的完整账目。它没有证明候选业务指标持续变好；一次 canary 也不授权无界生产长跑。

下一进入门是 02 单项目有限 WorkItem 窗口：沿在线反思提出的未决问题继续，但每轮都必须保留真实 API 使用、Receipt、trajectory、belief revision 和停止条件。至少出现跨轮可复现正业务证据后，才讨论持久生产；五项目扩展属于后续 Sprint，不以 02 的 canary 替代。

## 2026-09-11 单项目生产连续窗口

- 01:36 启动唯一 02 supervisor，01/03/04/05 保持暂停；这不是 Campaign 定时群发，而是一个 WorkItem 终态后立即读取持久项目状态并派发下一项。
- 首轮由五角色 MiniMax 审议选择并真实执行 `molecular_llm_greedy_dsl`，生成逐行 CSV、机器指标、分子结构图、比较图与 PDF。候选骨架差 `0`、QED 差 `-0.000679`、指纹多样性差 `-0.012502`，被否证。
- 第二轮真实引用首轮 cognition、Receipt 与 trajectory，并调整 DSL 参数复验；结果仍被否证。第三轮的证据多样性硬门随后改用 MaxMin，指纹多样性 `+0.144002`，但 QED `-0.040933` 越过质量护栏，因此仍未算业务提升。
- 01:36–01:51 共完成 32 次有账 LLM 调用、`218,541` tokens；token 数只证明模型参与，不能替代业务成效。三轮都有真实机器结果和终态审计，没有把负实验写成成功。
- 在线窗口发现并修复两类治理污染：新 DSL 漏入业务指标硬门，曾使首轮错误得到 `business_progress=true/reward=0.8`；bootstrap arm 被选择后又改写为方法 Event，导致 Selection 与执行动作身份分裂。历史错误均以 append-only revision 更正，不改写原记录。
- 修复后 bootstrap 只负责一次依赖建链，后续只允许真实方法/对接实验进入 Selector；Plan 中的 `action_selection_id` 直达终态；策略与 cognition 读取同一 trajectory 的最新 revision，旧错误奖励不再重复参与学习。
- 最终全仓回归 `1109 passed, 2 warnings in 140.62s`。02 在重载该修复后继续运行；“长期持续变好”仍需未来出现跨轮、可复现、满足质量护栏的正业务指标，当前不提前宣称。
