# Sprint 27：多实例真实推进与成熟双学习闭环

**状态**：In progress / runtime hard gates implemented / production evidence collecting  
**开始日期**：2026-09-09

## 目标

让五个实例都以可复核业务结果推进各自项目；让面向外部知识的主动学习完成“发现缺口—获取多源证据—形成 Candidate—下游消费—结果验证”；让面向 Partner 自身的自进化只有在真实业务指标改善后才能晋升。

本 Sprint 不以进程在线、任务数、LLM token、PDF 数量、Event 成功或参数变化作为完成证据。

## 三条独立闭环

### A. 多实例项目推进

每个实例最近窗口必须至少产生一项非重复、无 false-success、带真实产物的业务增量：

- 01：来源绑定的内容草稿或经用户授权后的实际运营动作；矩阵和风险清单本身不算持续推进。
- 02：同口径方法或 docking 对照，并保留候选变差的反例。
- 03：新的实验问题、同预算对照和方向明确的数值指标；只换参数重复谐振子不算成熟。
- 04：外部证据必须被后续采用动作实际消费；只下载、阅读和总结不算项目完成。
- 05：真实 Issue、源码 Candidate、隔离测试、回滚与后续业务效果；重复 inventory/gap matrix 不算推进。

### B. 外部主动学习

主动学习只面向外部知识。完成链为：

```text
knowledge gap → LLM 选题 → GitHub/论文真实获取与阅读
→ 可证伪 adoption Candidate → shadow 执行
→ 下一项目动作消费 Receipt/轨迹/直接来源 → 结果对照
```

来源获取成功与采用成功分账；采用上下文变大不等于项目改善。

### C. Partner 自进化

自进化只面向 Partner 自身 Event、策略或代码。完成链为：

```text
真实 Issue/Episode → LLM 因果诊断与反对假设
→ 最小代码/策略 Candidate → baseline/candidate 隔离验证
→ 独立 critic → 真实项目 canary → 后续 Reward/业务指标提升
→ promote 或 reject/rollback
```

“参数发生变化”与“重复减少”只能通过机制探针，不能通过业务晋升门。

## 已实现

- [x] 新增 `portfolio_improvement_audit` Event，分账审计五项目、外部主动学习和 Partner 自进化。
- [x] append-only trajectory 按最新 revision 投影，历史 correction 不重复计数。
- [x] 动作连续两次无正向终态时从即时动作池抑制；全部停滞时只保留一个最少采样逃生动作，避免死锁。
- [x] 01 新增 `01_evidence_backed_draft`，只从正文+URL 形成来源绑定草稿，保持 `publish_authorized=false`。
- [x] 03 新增 `03_md_integrator_comparison`，相同初态/步长/步数比较 velocity-Verlet 与 symplectic Euler。
- [x] 04 原生动作池新增 `research_adoption_context_shadow` 和 `04_adoption_effect_probe`，区分学习与采用。
- [x] 自进化代码 Candidate 增加领域业务 canary；没有同预算方向指标的 recipe 直接 rejected。
- [x] 移除没有后续业务增益证据的 03/05 自动参数策略生产映射；04 来源轮换保留观察，继续受本 Sprint 总门约束。
- [x] 分离 `selection_arm_id`/`experience_candidate_id` 与真实 `native_action_id`：前者记忆一个可证伪实验，后者验收底层 Event，不再把每次新 ID 当成新能力。
- [x] Reward 读回真实 Event `business_metrics`：来源全不可达、分子 Candidate 未赢 baseline、docking 分数变差均不得业务进展分。
- [x] QQ 只交付 PDF 与治理收集 JSON/CSV 分离；机器 sidecar 不发给用户，但仍进入 Receipt/轨迹验真，不再误报 `no_real_artifact`。
- [x] 已有一个支持 MaxMin 的 seed 且代码 Candidate 等待稳健性证据时，02 优先执行第二个同口径 seed，不被高 Reward docking 永久挤压。
- [x] Report v3 使用嵌入式中文无衬线字体、领域主题、真实指标 PNG、图题、改良表格和页码；机器 sidecar 仍不发 QQ。
- [x] QQ 五阶段回执改为单一职责短消息，隐藏 Event/strategy/绝对路径，指标使用中文业务名，最终消息不重复前文。
- [x] 将新版消息协议接入实例原生主生产路径；收到消息裁剪控制协议/Receipt/绝对路径，步骤消息显示业务动作而非 Event 名。
- [x] 分子方法报告图表中文化；候选实验“完成”与“改善”分账，负结果不再显示为笼统通过。
- [x] 真实解析生产 PDF 的页数、嵌图和字体；01–05 均保留新版实机交付证据，不用旧 PDF 或隔离渲染冒充生产验收。
- [x] 05 已完成 Report v3 实机交付：工程审查 3 页、1 张真实指标图、嵌入 SimHei，并收到 QQ 文件 ACK；五实例 PDF 表现层验收齐全。
- [x] 修复 `candidate_no_change` 中性观察被真实动作合同误判为永久 BLOCKED：不授予业务进展，不修改生产策略，但允许实例转向不同动作继续工作。
- [x] 修复 Event `strategy_id` 在首次业务测量发现后被空过滤器覆盖的问题；动作身份、指标门、重复检测和 Reward 现在读取同一 typed Event 结果。
- [x] 增加近期证据多样性门：高 Reward 的确定性探针连续重复时，强制选择最少采样的合格替代动作；即使健康过滤只剩一个高分臂，也仅重新放行一个受限反事实臂，LLM 无权绕过。
- [x] 原生“已收到”改为实例+规范化消息摘要去重；不同学习/项目阶段仍会通知。Candidate 负终态最终消息明确“未晋升、生产未生效”。
- [x] Report v4 改为领域对象可视化：网页用真实截图，分子用结构/pose，MD 用 trajectory，主动学习和自进化用证据链；黑屏截图 fail-closed。
- [x] 真实 Edge 小红书截图入 PDF 与固定 1BVR Vina pose 入 PDF 均完成实机验收；LLM 叙事编辑只解释机器证据。
- [x] 原生复跑暴露并修复 05 的已结算动作立即重复竞态：最近 arm 与拟选 arm 相同时强制选择另一合格臂，且该门位于 LLM/UCB 之后。

## 2026-09-09 启动审计

启动快照中：02 通过项目增量门；03/05 仅勉强各有少量正样本；01 为 0；04 最近窗口有学习但无业务采用，并含一个 false-success。外部学习基础链有真实来源和 Candidate，但下游因果绑定不足；现存 production activation 没有可验证的前后业务 Reward 提升。因此 Sprint 总门为 `ok=false`。

这份负结论是本 Sprint 的冻结 baseline，不能通过重写历史变成通过。

## 首轮生产观察

- 01 `01_evidence_backed_draft` 首轮形成来源绑定草稿，Reward `0.85`；相同输入后续两次均判重复 `-0.1`，会触发动作抑制。
- 03 `03_md_integrator_comparison` 首轮同预算对照为 `0.85`；直接重复为 `-0.1`，不再靠换文件名增加进度。
- 02 固定 pocket docking 新来源一轮为 `0.85`，既有真实主线保持。
- 05 的 LLM 提出 `turn_code_surface_rotation_v1`，但 `real_project_matched_canary_not_implemented_for_recipe`，因此 rejected、`production_effective=false`。这验证了新门确实阻断“行为变了即晋升”。
- 04 首次错误地在 adoption context 之前选择 effect probe，留下真实 `-0.4/false-success` 负样本；运行时现按制品存在性移除未满足依赖的 effect arm，等待重跑闭合。

全仓回归：`1035 passed, 2 warnings in 169.60s`。

## 第二轮运行诊断与收紧

- 外部主动学习的 typed context 已真实生成，含当前 Receipt、3 条同项目轨迹、2 条直接 Harness 源码证据，且后续 `04_adoption_effect_probe` 通过 5/5 消费检查。因为这是采用链闭合而不是业务优于 baseline，仍不写成“成熟”。
- 发现 QQ 的“只发 PDF”策略使 JSON-only 采用 Event 在治理入参中丢失制品；已拆分交付文件和 Event 输出文件两个通道。
- 发现旧 Reward 只看“完成 + 文件”，导致 02 的劣化 docking 和被否证方法也可得 `0.85`；已改为方向明确的指标门。
- 第一次新代码 Candidate 尝试因 MaxMin 只有 1 个支持 seed 而诚实 rejected；运行时已转向补齐第二个 seed，不降低预注册门。
- 02 随后真实完成第二个 MaxMin seed（指纹多样性 `+0.106051`，平均 QED `-0.033408`），与既有 seed（`+0.137046/-0.042774`）共同通过预注册业务 canary；round-robin 负样本保留。
- 05 因此自动生成真实 Python diff，baseline-fail/candidate-pass 并通过 27 项聚焦回归。健壮 JSON 解析后，独立 MiniMax critic 明确 `fail/reject`：指出样本仅 2 seeds、SA 退化、scaffold 无增益和多目标 Reward hacking 风险，故候选仍 rolled back。这是正确的自进化负终态，不是成熟通过。
- 真实运行暴露 Candidate 曾在 critic 之前短暂替换生产文件，与全量测试产生竞态。现改为临时完整仓库副本集成测试，业务 canary/行为探针/回归/critic 全通过且 preimage 未变后才单次原子安装。
- 空 `truth_audit={}` 不再被视为验真失败；3 条近期错标轨迹仅追加 correction，失败状态和负 Reward 保持不变。

本轮修正后定向回归 `68 passed`；收紧主动学习业务 uplift 门后定向回归 `21 passed`；最终全仓回归 `1039 passed, 2 warnings in 154.71s`。

Report v3 与消息主路径接入后，最终全仓回归更新为 `1040 passed, 2 warnings in 197.79s`；最终文案收口再通过 `21 passed`。接线过程中出现的 `result` 提前引用已作为真实失败记录并修复，不能将该轮计为项目进展。

## 05 生产复验与反重复收口

- 05 曾进入 `BLOCKED`，真实原因不是资源不足，而是中性的 `candidate_no_change_observation_recorded` 被业务真实动作合同二次审查。修复后通过正式 evidence-bound unblock 恢复，并连续完成代码 Candidate 决策和失败路径探针；负 Candidate 保持 `rolled_back/production_effective=false`。
- 随后观察到 `05_failure_path_regression` 在短窗口重复获得 `0.85`。根因包括 typed `strategy_id` 被发现调用清空，以及 UCB 在其它臂被历史负样本抑制后反复利用单一高分臂。两处均已修复并增加回归。
- 真实生产选择 `project_action_80c98ccc90dce57c` 从重复失败路径探针切换为 `05_event_contract_inventory`，原因 `evidence_diversity_escape_from_single_repeated_arm`，机器字段 `evidence_diversity_gate_applied=true`；不是报告文字推断。
- 新 05 PDF 为 3 页、1 图、82,645 bytes，嵌入 SimHei，并由 QQ 文件 ACK 确认。消息指标已使用“真实读取源码、聚焦回归通过、识别缺口、Candidate 规格数”等中文业务名称。
- 这证明了“发现重复并换动作”的运行机制，不证明长期自进化成熟。现有探针对源码变化敏感，仍必须由真实 Issue、matched canary、独立 critic 和激活后业务 uplift 决定是否晋升。
- 最终全仓回归：`1045 passed, 2 warnings in 160.95s`；相关聚焦回归 `81 passed`。

`no_new_candidate` 只是“没有新证据支持重复尝试”的中性自进化观察：`learning_progress=false`、`self_evolution_progress=false`、Reward `0.0`。历史错标通过 append-only revision 修正，不改写原记录。

14:30–14:54 的模型调用账本记录 100 次调用、254,351 tokens，覆盖五实例项目动作审议、Hypothesis Candidate 设计/critic、分子假设及自进化诊断/critic。这证明 LLM 已参与关键认知 Event；它不替代机器指标、回归、Receipt 和晋升门。

当前审计快照：五项目最近窗口项目进展门 5/5；外部主动学习的“发现→候选→shadow→下游消费”4 门通过，但新增的第 5 门 `matched_downstream_business_uplift=false`，因此成熟主动学习为 4/5。Partner 自进化为 2/3，缺口是 `post_activation_business_uplift=false`。由于最新 Candidate 被独立 critic 合理拒绝，Sprint 总门继续 `ok=false`。

## 完成门

- [ ] 五项目最近冻结窗口全部有真实业务增量、真实产物、零 false-success。
- [ ] 至少一个新外部学习 Candidate 被 shadow 消费，并改变后续可证伪动作；同项目结果优于未采用 baseline。
- [ ] 至少一个 Partner 自进化 Candidate 在真实 Issue 上通过隔离、critic、生产 canary 和回滚演练。
- [ ] Candidate 激活后至少两个真实项目终态优于激活前冻结窗口；否则自动 rejected/rollback。
- [ ] 全仓回归通过，Event-first、manual_stable、QQ 步骤消息和动态资源仲裁无回退。
- [ ] 五实例新版 PDF 实机交付均达到“内容与图一致、中文字体、至少一个真实可视化、只发 PDF”；无数值的任务可以明确无图而不虚构。

达到全部机器门之前，只能称“闭环正在收敛”，不得称主动学习成熟或自进化持续变好。
