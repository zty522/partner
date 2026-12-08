# Partner Core v1 完整运行预期效果报告

> 文档性质：冻结的产品与验收设计基线。后续测试必须逐条与本文比较；测试中临时补做的功能不能反向改写预期来制造“通过”。如需修改预期，必须升版本并记录原因。

## 1. 一句话目标

用户只发送一条明确任务消息，Partner 应把它转化为一个有界、可观察、可复核的 Event Flow：真实推进项目；在证据要求下自主决定是否迭代和主动学习；在项目链结束后审计并尝试改进 Partner 自身；按消息预算同步进度；由专门 Event 生成网页报告和 PDF；若消息声明要做 benchmark，则在同一根运行中自动创建隔离 benchmark 子 Flow，并把结算写入最终报告。

一次运行成功不等于“所有 Event 都执行完”。成功必须同时满足：业务产生可测增量、证据链完整、用户能理解过程、渠道送达一致、失败没有被掩盖、主动学习和自进化没有越权归因。

## 2. 示例触发消息与结构化信号

建议使用以下消息形态：

```text
[BENCHMARK]
请实例 02 推进分子生成项目：在冻结数据、划分、模型和预算下，比较 baseline 与加入 target-level feature 的 candidate。最多两轮。若第一轮暴露可解决知识缺口，可主动学习并在下一轮消费。项目结束后固定执行 Partner 自身审计和一次有界自进化。生成最终网页报告与 PDF，并发送 Web 和 QQ。

研究预期：RMSE 至少降低 0.03。
失败条件：CI 跨过无改善区、发生靶点泄漏、官方 test 参与调参、超预算或产物污染。
```

`[BENCHMARK]` 或等价的结构化字段 `execution_constraints.benchmark.enabled=true` 是硬触发信号。普通文本中偶然出现“测试一下”不能自动升级为昂贵 benchmark。解析 Event 必须保存原始文本和结构化信号，不得只保存摘要。

## 3. 根 Flow 的预期结构

根 Flow 建议命名为 `partner_full_run@1.0.0`，仅负责依赖、预算和子 Flow 编排；业务逻辑全部由 Event 完成。

```mermaid
flowchart TD
  A[intake_flow] --> B[intent_and_plan_flow]
  B --> C[commitment_freeze]
  C --> D[project_round_1]
  D --> E[round_settlement]
  E -->|直接迭代| H[project_round_2]
  E -->|知识缺口| F[active_learning_flow]
  F --> G[learning_handoff_commitment]
  G --> H
  H --> I[project_settlement]
  C --> J[benchmark_protocol_freeze]
  I --> K[benchmark_experiment_flow]
  J --> K
  K --> L[memory_update_flow]
  L --> M[post_run_partner_audit]
  M --> N[autonomous_evolution_flow]
  N --> O[final_report_flow]
  O --> P[multi_channel_delivery]
  P --> Q[deterministic_acceptance]
  Q --> R[root_settlement]
```

### 3.1 为什么 benchmark 协议先冻结、实验后执行

benchmark 的问题、arms、指标、重复协议、预算、guardrails 和失败条件必须在看到 candidate 结果前冻结；但 benchmark 的实际 subject arms 可在项目候选与学习 handoff 准备好后执行。这样既允许 benchmark 使用本轮候选，又防止看完结果再改评价标准。

### 3.2 根 Flow 的终态规则

根 Job 只能在以下条件都满足时标为 `completed`：

1. 所有必需子 Flow 终态存在；
2. 项目 Settlement 有测量证据；
3. 若触发 benchmark，Benchmark Settlement 已写入；
4. 报告质量检查通过；
5. Web 有可见 receipt，QQ 文本与 PDF 有平台 ACK；
6. PDF ACK 哈希等于当前报告哈希；
7. 运行后审计和自进化结算存在，自进化可以是 `promoted/rejected/inconclusive/no_change`；
8. 确定性效果验收没有必需失败项。

若项目本身得到阴性结论，但协议正确、证据完整，Job 仍可 completed；报告必须写“假设被否证”，不能写“任务失败”。基础设施或证据缺失才是运行失败。

## 4. Event 级预期时序

### 阶段 A：接收、理解与计划

| 顺序 | Event | 关键输入 | 必须输出 | 失败处理 |
| --- | --- | --- | --- | --- |
| A01 | `message.intake_record` | 原始消息、发送者、渠道、实例 | 不可变原文、request hash | 无原文则拒绝运行 |
| A02 | `intent.contract_propose` | 原文 | 目标、约束、成功/失败条件、预算、报告与 benchmark 标志 | JSON 无法解析则有限重试 |
| A03 | `intent.contract_critic` | 原文、合同 | 遗漏、冲突、越权项 | 不能擅自放宽失败条件 |
| A04 | `flow.plan_propose` | 经审查合同、Event catalog | 有界 Flow 候选 | 禁止生成未知 Event |
| A05 | `flow.plan_compile` | Flow 候选 | 依赖、循环、预算、权限检查 | 硬失败不执行 |
| A06 | `core.jev_evaluate` | 类型化候选 | 风险、类型匹配、弃权 | 仅顾问，不替代评价器 |
| A07 | `core.latent_forecast` | 候选与状态 | 未来状态/风险预测 | shadow 模式可弃权 |
| A08 | `commitment.freeze` | 最终计划 | 冻结 Flow、预期、评价器、失败条件 | 生成 content hash |
| A09 | `notification.compose/critic/send` | Commitment 摘要 | 第 1–2 条用户消息 | Web/QQ 分别记 receipt |

### 阶段 B：项目第一轮

`project_round_1` 至少包含 recall、inspect、hypothesis、plan、commitment、execute、verify、reflect、settlement。执行 Event 必须保存命令 argv、cwd、return code、stdout/stderr 摘要、输入哈希、输出文件哈希和耗时。验证 Event 重新读取产物，不能相信 execute 的自然语言总结。

第一轮输出是 baseline 证据包：数据版本、split hash、group 定义、模型配置、seed、预算、逐样本预测、主要/次要指标、泄漏检查和失败边界。第一轮不得偷跑 candidate。

### 阶段 C：迭代选择

`round.settlement` 只能选择四条路径：

- `stop_scientific`: 已得到足够结论；
- `iterate_direct`: 候选不依赖新知识，可直接进入下一轮；
- `learn_then_iterate`: 存在明确、可解决、会改变下一步的知识缺口；
- `blocked`: 缺少数据、权限或外部条件，无法在预算内继续。

Settlement 必须引用具体证据，并形成下一轮差异表。下一轮只允许预先声明的差异；数据、split、主要评价器和预算必须冻结。

### 阶段 D：主动学习

只有 `learn_then_iterate` 才触发：

1. `learning.question_formulate`：把知识缺口写成可回答问题；
2. `learning.source_plan`：声明允许的本地/外部来源与选择理由；
3. `learning.retrieve`：真实读取或下载，保存 URL、版本、时间和哈希；
4. `learning.deep_read`：输出逐条结论与精确引用；
5. `learning.cross_check`：冲突、过时、适用边界；
6. `learning.adoption_propose`：把知识变为可执行改变；
7. `learning.adoption_critic`：排除不可测或泄漏方案；
8. `learning.handoff_freeze`：生成版本化 handoff；
9. `memory.candidate_write`：只写“待下游验证”的候选知识。

学习 Flow 完成只能宣称“形成合格 handoff”。后一项目轮必须在计划、命令或配置中引用 handoff hash；随后 `learning.downstream_settlement` 做匹配比较。只有此时才能宣称“学习被采用并与改善相关”。若要声称因果提升，必须运行三臂 benchmark：不学习、学习但不消费、学习且消费。

### 阶段 E：第二轮项目迭代

第二轮的 plan 必须自动带入：baseline receipt、第一轮 Settlement、learning handoff、允许差异和停止条件。执行后产出 candidate 证据包，验证 Event 检查：

- sample_id 集合一致；
- split/group 完全复用；
- 官方 test 没有参与选择；
- 只有 declared feature 或 declared action 变化；
- 时间与计算预算没有超限；
- 逐样本预测可配对；
- 主要指标与 guardrails 都可重算。

结算同时比较三件事：candidate 对 baseline、实际效果对冻结预期、实际结果对失败条件。不能只写“比 baseline 好”。

### 阶段 F：自主 benchmark

只要 intake 中存在 benchmark 硬标志，规划器必须把 `benchmark_experiment` 子 Flow 写入冻结计划，不能等项目结束后临时决定是否测试。

预期 Event 顺序：

1. `benchmark.signal_validate`
2. `benchmark.protocol_resolve`
3. `benchmark.environment_preflight`
4. `benchmark.run_freeze`
5. `benchmark.variant_plan`
6. `benchmark.variant_parity_check`
7. 各 arm 的 `submit → checkpoints → collect → integrity → metric`
8. `benchmark.execution_parity_evaluate`
9. `benchmark.paired_compare`
10. `benchmark.expectation_compare`
11. `benchmark.guardrail_evaluate`
12. `benchmark.jev_evaluate`（shadow）
13. `benchmark.llm_judge`（仅语义指标、双顺序盲评、shadow）
14. `benchmark.aggregate`
15. `benchmark.settlement`
16. `benchmark.effect_record`
17. `benchmark.report_compose/verify`
18. `benchmark.run_close`

父 benchmark 持有隐藏标签和 evaluator；subject 只能看到公开任务、冻结预算和当前 arm。每个 arm 从隔离工作目录启动，不能读取另一 arm 的产物。必须设置 CP0–CP7 检查点：输入冻结、计划、Commitment、执行、验证、学习消费、结算、交付。

预期 benchmark 结果至少包括：每 arm 指标、效应量、95% CI、重复 seed/fold、硬 guardrail、无效运行数、成本和时延。LLM/Jev 可以解释复杂质量，但不得覆盖确定性指标与硬门。

### 阶段 G：记忆

- 经验：本轮被证据支持的可复用事实；
- 成长：经过 benchmark 或生产验证的能力变化；
- 习惯：用户长期偏好，例如 standard 消息模式；
- 待验证知识：主动学习所得但尚未完成下游因果验证的内容。

每条记录必须包含 source event、artifact hash、适用范围、失效条件和验证级别。下一轮 recall 后还要记录哪条记忆被消费到了哪个 Event 参数，否则“写入记忆”不算完成。

### 阶段 H：Partner 自进化

自进化固定在项目、benchmark、初步报告草稿和记忆之后触发，改进对象只能是 Partner 机制。项目 RMSE、分子生成质量等属于项目迭代，不能作为 Partner 源码补丁的评价指标。

审计维度固定包括：消息理解、Flow 规划、Event 输入输出、执行真实性、迭代质量、主动学习及消费、项目推进、消息事实性与密度、报告、Web/QQ、记忆消费、日志规模、时延和恢复行为。

候选进入实验的硬门：本轮证据、稳定复现器、真实 target files、冻结预期、独立评价器、回滚方案。实验顺序为 baseline → candidate → matched comparison → release baseline/candidate → apply → fresh-process reload → production verification；任何门失败都必须 rejected 或 inconclusive。`promoted` 必须同时有代码哈希、应用回执、新进程验证和回滚状态。

### 阶段 I：最终报告与交付

报告 Flow 在自进化结算后生成最终版，因此一份 PDF 可以同时覆盖项目、主动学习、benchmark 和自进化。报告流程：sources collect → outline → visual plan → visual render → draft → claim verify → PDF render → PDF quality review → message compose → critic → Web/QQ send。

发送前冻结报告 SHA-256。QQ bridge 发送前重算，ACK 回写相同 SHA-256；Web ArtifactIndex 指向同一哈希。发送完成后只运行确定性 post-delivery acceptance，不再修改业务结果。

## 5. standard 消息预期

正常成功运行允许 8–15 条；本基线用满 15 条，把项目迭代和自进化候选迭代明确展示出来。消息不是逐 Event 日志摘要，而是面向用户的决策节点。每条必须包含“发生了什么、使用了哪一轮证据、产生了什么差异、下一步”。

1. 已接收并说明理解和下一步；
2. Flow/Commitment 已冻结，说明轮数、benchmark 和报告；
3. 第一轮 baseline 完成；
4. Settlement 决定主动学习或直接迭代；
5. 主动学习 handoff 完成；
6. 第二轮设计冻结，明确 receipt、handoff、唯一差异和禁止变化；
7. 第二轮 candidate 与匹配比较完成；
8. benchmark 协议冻结并开始；
9. benchmark Settlement 完成；
10. 项目最终结论与完整迭代轨迹；
11. Partner 自审计与自进化问题入门；
12. 自进化 Attempt 1 失败、失败分析和 Attempt 2 差异；
13. Attempt 2 与最终 promoted/rejected/inconclusive 裁决；
14. PDF 与网页报告已生成并进入渠道；
15. 全链验收、QQ/Web ACK 和终态。

Event 失败立即发送，不受 15 条预算限制；重复重试只更新同一通知身份。audit/debug 模式可展开更多消息，但不能改变业务执行。

## 6. 最终 PDF 的预期内容

PDF 面向项目负责人阅读，建议 6–10 页：

1. 封面：具体项目名、Job/实例、日期、结论标签；
2. 一页决策摘要：研究问题、结论、主要效应、CI、是否达到预期、关键 guardrail；
3. 冻结协议：baseline/candidate 唯一差异、数据、split、模型、预算、失败条件；
4. 项目轮次：每轮动作、实测结果、为什么继续；
5. 主动学习：知识缺口、真实来源、采用内容、handoff、下游消费及归因边界；
6. benchmark：arms、重复协议、效应量、CI、硬门、无效运行、Jev/LLM shadow 判断；
7. Partner 自进化：审计问题、候选、测试、裁决、是否应用与回滚；
8. 运行与交付：Event/Flow 数、耗时、消息数、日志大小、Web/QQ/PDF ACK 哈希；
9. 局限与下一步；
10. 紧凑证据索引。

PDF 质量硬门：中文可搜索；没有乱码、截断和页面越界；所有图来自真实数值；主要主张有 evidence ref；当前 PDF hash 与两个渠道一致；不得把运行元数据画成科研结果图。

## 7. 网页报告的预期内容

网页首先服务于理解，其次服务于审计。首屏显示权威状态、核心结论、主要指标、95% CI、冻结/泄漏/预算、学习消费、benchmark、自进化和双渠道状态。其后按顺序显示：

- 运行阶段时间线；
- 里程碑消息；
- benchmark 对照与检查点；
- 项目、学习、自进化三条效果链；
- 当前读者产物；
- 折叠 Flow DAG；
- 分页业务 Event；
- 可切换基础设施 Event；
- 单 Event 输入/输出/哈希/耗时检查器；
- 历史失败与恢复记录。

网页不得只显示绿色 completed；必须显示失败过什么、如何恢复、哪些主张尚未证明。设计样例见 `web/index.html`。

## 8. 一次测试怎样与本报告逐条比较

测试前复制 `acceptance_checklist.json` 为本次运行的 acceptance manifest，并冻结代码版本、模型配置、消息和数据。运行过程中 Event 自动填充 actual/evidence；不能由操作者事后补写成功值。终态 evaluator 输出 pass/fail/not_applicable 和原因。

测试报告至少给出：总必需项、通过数、失败项、与上一次差异、新增回归、人工视觉复核、未证明声明。任何必需失败都不能称为“完整符合预期”。若只是链路跑通，应明确写“mechanical closure passed, effect acceptance failed”。

## 9. 当前实现与本预期的已知差距

截至本基线冻结时：消息 standard 规则已实现但尚无一次全链真实 Web/QQ 验收；PDF 内容和排版样例已形成，但旧 v17 QQ ACK 缺哈希；主动学习已证明 handoff 消费，尚未用三臂实验隔离学习本身的因果贡献；自进化已能诚实拒绝无效候选，但还没有稳定证明自动产生并晋升有效 Partner 补丁。后续工作必须围绕这些明确差距收敛，不能继续以新增零散功能替代验收。
