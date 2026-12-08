# Event/Flow 效果闭环修复（2026-10-05）

## 目标与边界

本轮针对实例 01 在长短运行中表现出的“流程走完但效果不成立”进行机制修复。修改优先落在 Event 与 Flow，其次才落在 Intake、Runtime 和展示边界。按操作者最终指令，本轮停止了已经发消息触发的 20 分钟诊断运行，不再启动测试；本文记录代码修改及尚未验证的边界。

## 问题与修改

### 1. 单轮完成被误当成整次研究完成

新增 `cycle.research_preflight`，在所有轮次之前冻结运行级研究问题、语料准入规则、测量合同、完成层级和跨轮问题池。`cycle.problem_portfolio_update` 只接受问题池内的合法问题 ID；Settlement ID 不再能冒充研究问题 ID。`cycle.iteration_budget_guard` 区分动作完成、假设结算、研究问题结算和整次运行完成；期限未到、问题池未耗尽时转向下一项不同问题。

### 2. Event Flow 计划缺少 Core 依赖，运行到 Commitment 才失败

`project_cycle_round` 的当前版本强制包含 `core.state_build → core.latent_forecast / core.jev_evaluate → core.commitment_freeze`。独立 blueprint critic 必须保留该依赖链以及执行、输入消费验收、结果核验、反思、Settlement、下一步判断、问题池更新和预算守卫。规划结果仍由 LLM 提出，Runtime 只在缺失硬节点时按注册顺序修复结构。

### 3. 合格语料已找到，但执行 Event 回退到空目录或日志

新增三层证据门：

1. `cycle.input_eligibility` 从索引结果中拒绝日志、项目说明、临时产物和历史实验文件，只保留当前研究可用来源；
2. `cycle.input_adequacy` 判断这些来源是否足以支持声明的指标。例如 precision/recall 必须有冻结标签和正负/对照类别，只有正类论文摘要不能进入评分；
3. `project.input_consumption_verify` 要求执行 Event 写出 `input_consumption.json`，逐项核验实际消费路径、冻结 SHA-256 和用途。没有消费回执时，文件即使生成也不能支持科学主张。

`project.outcome_verify` 现在分别输出执行、产物、输入消费、指标协议、匹配比较和科学主张六层状态。

### 4. 空语料上的零分 baseline 被 LLM 说成目标完成

下一步裁决仍由 LLM 完成，但确定性预算守卫会读取 `scientific_claim_supported`。只有脚本运行或文件存在时，不能结束研究。若输入不足以支持指标，round design 会冻结标注/负例/对照协议任务，而不是继续产生无意义的 baseline 数值。

### 5. baseline/candidate 要求在 benchmark 节点中被记成“未请求”

自然语言中的基线、候选、对照或改善要求会进入 `project_matched_comparison_required` 状态。`benchmark_settle` 不再把它覆盖成 `not_requested`。`cycle.assess` 只在 `project.outcome_verify` 的分层证据表显示同输入比较完成且科学主张成立时，才认定项目内比较完成。

### 6. 主动学习只有检索计划，没有真实来源和可消费 handoff

`active_learning.source_plan` 现在要求查询有明确 `text`，来源必须是可直接读取的精确 URL；禁止通配符、列表页和从记忆猜测历史 Job 路径。`source_retrieve` 解析结构化查询和下载步骤，并可使用父 Flow 交付的当前轮合格、哈希冻结来源作为网络不可用时的保守回退。失败后只允许一次不同查询/来源恢复；两次均失败会作为负证据继续，不再伪装成“已学习”。评估状态新增 `attempted_failed`，与 `learned_not_consumed`、`consumed_not_improved`、`improved` 分开。

### 7. 主动学习内容是否改变后续行动无法证明

round design 显式接收冻结 handoff 文件；`cycle.iteration_learning_effect` 只有在后续执行引用 handoff，且产生匹配 baseline/candidate 证据时才结算改善。生成阅读摘要、handoff 文件或改变措辞都不算效果。

### 8. 自进化没有发现运行中已经显现的 Partner 问题

`cycle.partner_audit` 增加确定性审查：

- 合格输入没有被执行消费；
- 已完成轮次缺少 design、critic、reflection、next-decision 的成功模型调用回执；
- 主动学习运行但没有来源绑定 handoff；
- deadline 未到且问题池未耗尽就结束；
- 执行合同、输出根、实际 Flow 哈希或重复机制失败异常。

这些问题必须带复现器、独立评价器和真实 Partner 目标文件，才允许进入自进化门；项目指标仍不能冒充 Partner 自身缺陷。

### 9. LLM 调用量少且调用位置不对

不再用 token 总量作为成功标准。复杂认知被固定在有语义职责的 Event：运行级协议、语料准入、轮次设计、独立 critic、结果反思、下一步裁决、问题池选择、主动学习阅读与综合、运行后机制审计、消息事实审查和报告主张审查。运行后审计检查这些认知 Event 是否真的留下成功回执，防止大量本地节点制造“完成”表象。

### 10. 消息和 PDF 先发送，之后才发现越界主张

`project_cycle` 当前 Flow 把跨层语义审计移到所有发送之前：

`FinalRunState → RunNarrative → semantic_claim_audit → semantic_claim_repair → semantic_claim_reaudit → 消息与 PDF`。

第一次审计拒绝时，repair Event 只能依据不可变 FinalRunState 收窄对外叙述；第二次不通过则不能发送。模型不可用时降级为确定性的安全叙述，不编造研究结论。PDF 仍由自己的 claim verifier 审查，质量 Event 还强制检查“核心结论、研究问题、结果、局限”四个研究章节、邻近证据引用，并禁止正文被 Event/Flow 日志占据；运行过程只能放短附录。

### 11. 子 Flow 已被父 Flow 恢复，Job 页面仍显示旧失败

Runtime 在父 Flow 接管恢复后清除 Job 的陈旧 child error。失败仍保存在子 Flow 的权威记录中，但不会继续作为正在运行 Job 的当前错误显示。

### 12. 意图模型超时使明确项目消息在入队前等待数分钟或直接失败

三次意图调用共享 75 秒预算。若消息已经包含明确 `project_id` 或显式 improvement mode，模型暂不可用时从原始消息和结构化约束冻结保守 Intent Contract，并记录 `intent_degraded`；模糊消息仍然拒绝，避免凭空选择项目。

## 当前 Flow

项目父 Flow：

`接收与 Intent → research_preflight → benchmark request/settlement → 动态迭代控制器 → assess → seal → Partner audit/evolution → FinalRunState → 发送前语义审计与修复 → Web/QQ 消息 → 研究 PDF → 跨渠道同源核验 → 经验/成长/习惯 → 最终总结`

单轮子 Flow：

`input_resolve → input_eligibility → input_adequacy → round_design → blueprint_critic → recall/inspect/plan → Core state/forecast/Jev/Commitment → action_execute → input_consumption_verify → outcome_verify → reflect → Settlement → learning effect → LLM next decision → problem portfolio update → deterministic budget guard`

主动学习子 Flow仍保持“问题—来源计划—真实下载—校验阅读—综合—采用—handoff”的职责链，由父控制器负责失败换源和下游消费结算。

## 验证状态

本轮没有执行独立测试，也没有完成新的端到端运行。曾经发消息启动的 20 分钟诊断在操作者要求后被停止，worker 已终止且 Job 写入取消请求。中断前观察到的现象只用于定位：运行级问题池和语料准入生效，空语料 baseline 未被分层 verifier 判成科学成功；同时暴露了输入未消费、问题 ID 类型混淆和主动学习无真实来源三项缺陷，以上均已进入本轮修改。所有新版本效果仍需下一次由用户决定的真实消息运行验证。
