# Partner 系统收敛审计：先缩回可理解、可验证的核心

updated_at: 2026-09-10
authority: canonical
status: audit_complete_runtime_frozen

> 实施后附注（2026-09-10）：本文件保留审计时点，不改写历史。其“单向收敛实施顺序”第 1–5 项及第 6 项的生产所有权切换已在 Sprint 31 首轮实现；02/04/05 有界黄金链和一个 02 Application 生产 WorkItem 已通过。长期成熟与旧模块物理删除仍未宣称，最新权威状态见 `docs/sprints/sprint_31_认知内核与运行时单向收敛.md`。

## 结论先行

Partner 当前不是“没有能力”，而是已经积累了不少真实执行能力，却被过多控制层、兼容层和相互冲突的完成合同包住了。
系统能调用模型、运行领域 Event、生成真实文件、做真值审计，也能保存大量证据；但它目前不能把这些能力稳定地组合成
“理解目标 → 做一件有价值的事 → 验证 → 承接下一步”。

2026-09-10 17:33–21:03 的生产窗口是最清楚的反例：4 个实例共形成 53 个 Task，调用 MiniMax 125 次、
消耗服务商实报 246,946 tokens；35 个项目动作最终全部被治理层判为失败/false-success，16 个完成项是对这些失败的
内部学习观察，02 没有获得运行槽。系统很忙、模型也确实在调用，但有效业务闭环接近零。

因此下一阶段不应继续添加 Event、Sprint、状态机或前端功能。应先做一次单向收敛：确立一个事实模型、一个继续执行者、
一个最小认知内核和三条彼此独立的黄金链路。迁移完成前，自动原生监督器保持停止。

## 审计边界与运行快照

本审计只读取源码、配置、文档和运行证据；没有删除历史数据，没有改生产代码，没有启动新任务。

- 快照时间：2026-09-10 21:01–21:03（Asia/Shanghai）。
- 当时 `partner-instance-native.service` 已持续约 3 小时 28 分，监督 01、03、04、05；02 处于持久 `BLOCKED`。
- 监督器约占 2.9 GiB 内存，峰值约 3.1 GiB；资源仲裁给出 5 槽，但实际只有 4 个子实例。
- 21:03 后已停止唯一 instance-native supervisor，并确认没有 `run_instance_native_runtime` 或
  `python -m partner --instance-id` 子进程残留。停止操作不删除队列、Task、Receipt 或账本。
- 当前持久 native 状态并非干净等待态：01/03 为 `LEARNING_DISPATCHED`，04 为 `LEARNING_TRIGGERED`，
  05 为 `PROJECT_DISPATCHED`，02 为 `BLOCKED`。恢复前必须先做状态归约，不能直接重启后接着制造任务。

## 真实生产执行路径

当前主要路径不是一条简洁 Event 链，而是以下多层组合：

```text
GUI / TUI / QQ
  ├─ 部分请求 → Application Project/Job
  └─ 兼容请求 → 实例 desktop_inbox / QQ callback
        → MindEvent.USER_MESSAGE
        → InteractionOrchestrator
        → MindEvent.BATCH_PLAN
        → BatchPlanner
             ├─ 普通消息：LLM 规划
             ├─ instance-native project：固定路由 + UCB/LLM 受限选择
             └─ 若干学习/实验请求：deterministic_event_route，明确 llm_calls=0
        → 187 个 Harness Event 的注册表
        → Harness / RobustExecutor
        → manual_runtime 真值、Receipt、trajectory、Issue
        → instance_native.handle_terminal
        → 下一项目动作 / 一次学习中断 / yield / blocked
        → Event Fabric 再投影一份 Event/Summary/Selection
```

同时仓库还保留 Campaign、Research Loop、continuous policy loop、automatic iteration、cron、自愈、旧 GUI/TUI
等实现。配置虽然关闭了其中多数路径，但代码、文档、Event 注册和状态目录仍共同存在，维护者必须一直判断“现在究竟走哪套”。

### 规模信号

- `partner/`：401 个 Python 文件，约 146,139 行。
- `shells/`：40 个 Python 文件，约 31,793 行。
- `scripts/`：44 个 Python 文件，约 6,922 行。
- 默认 Harness registry：187 个 Event；函数注释仍写“29 New Generic Events”，说明注册边界已失去同步。
- 最大单文件：`partner/mind/executor.py` 约 668 KB、`partner/mind/harness.py` 约 326 KB、
  `partner/planner/batch_planner.py` 约 186 KB、`interaction_orchestrator.py` 约 143 KB。
- registry 中至少 43 个 handler 来自 `mind.harness`、21 个来自 `active_learning_events`、15 个来自 v2 control；
  Event 已同时承担工具、流程、策略、兼容入口和产品展示语义，不再是单一抽象层。

## 生产窗口的证据结论

### LLM 不是没调用，而是贡献位置失衡

17:33–21:03 的共享 API ledger：

| 用途 | 调用数 | tokens | 实际作用 |
|---|---:|---:|---|
| `project_action_deliberation`（含 reduction） | 52 | 135,438 | 只能在预置动作臂中选择，不能提出新动作 |
| `self_evolution_causal_diagnosis` | 68 | 103,387 | 对反复出现的失败做诊断文本 |
| `self_evolution_code_candidate` | 4 | 8,121 | 生成受限代码 Candidate |
| 合计 | 125 | 246,946 | 124 成功、1 失败 |

问题不在 token 太少，而在高价值语义入口过窄：LLM 大量解释同类失败，但动作集合主要由代码硬编码；它不能充分重构问题、
补全目标、提出新的可证伪工作单元，也没有对“继续做是否仍有意义”拥有受约束的停止/转向建议权。相反，若干名为主动学习的
关键路径在 `BatchPlanner` 中被明确标成 `deterministic_event_route` 和 `llm_calls=0`。

### 项目动作与内部学习形成失败振荡

抽样窗口内的 53 个 Task：

- 35 个项目动作全部终态失败，trajectory 多数为 `false_success=true`、`artifact_completion=partial`、Reward `-0.4`。
- 16 个内部学习观察完成，通常 Reward `0.55`，但 `business_progress=false`、`production_effective=false`。
- 另有 1 个 pending 和 1 个无法由当前 trajectory 字段归类的 done Task。
- 02 没有新 Task；其 native 状态仍是 12:20 留下的 `BLOCKED`。

重复非常具体：03 的 temperature sweep 5 次、integrator smoke 4 次；04 的 adoption effect probe 6 次、
research adoption shadow 3 次；05 的两类固定 Candidate 报告各 4 次。LLM 审议没有突破预置动作臂，UCB 多样性门只是在
有限模板之间轮换。

### P0：Sprint 30 通知策略与旧完成合同冲突

Sprint 30 为了停止 QQ 洪流，把 instance-native 后台步骤和 PDF 标成 `event_fabric_only`，不要求用户渠道 ACK；这是合理的
产品方向。但 `record_manual_task_outcome()` 的旧合同仍规定：原生项目有 artifacts 且 `delivery_confirmed=false`，又不属于
learning observation 时，任务必须判为 `manual_outcome_rejected`。上游虽传入 `local_observation_confirmed`，该值并没有成为
原生项目的通用验收输入。

结果是：Event 本身可以成功、指标也可以通过、PDF/JSON/PNG 也真实存在，却因后台刻意不推 QQ 而被登记为 delivery high
Issue 和 false-success；`instance_native.handle_terminal()` 随即触发自进化诊断，学习结束回到项目后再次遇到同一合同。
这是本窗口所有业务动作归零的主要系统性机制，不能靠增加模型调用或再加一个 Event 修复。

## 状态与文档膨胀

### 多套事实账本

当前同时存在 application jobs、task queue、active plan、project state/receipt、native state/events、event decisions、
event pipeline、Harness runs、Event Fabric 三账本、trajectory、Episode、Issue、experiment、promotion、evolution epoch 等。
它们各自有合理历史来源，但缺少一个“谁是状态、谁只是投影”的单向规则。

截至审计：

- 5,599 条 trajectory（约 12.8 MB）；
- 5,921 个 Episode 目录；
- 1,687 条 Issue；
- 1,836 份 native action selection；
- 148 个 code Candidate 目录；
- 954 个 repair proposal、989 个 diagnosis、327 个 active-learning experiment；
- 19,007 条 context selection（约 17 MB）；
- 旧 evolution ledger 9,420 条，新 epoch 2 为 2,634 条；
- Event Fabric 当前为 483 条 Event、241 条 Summary、124 条 Selection。

这些数字不是成熟度指标。当前恰恰出现“账本持续增长，但业务全部失败”的情况。

### 文档权威冲突

`docs/catalog.yaml` 有 117 个条目，其中 114 个被标为 `current` 或 `canonical`；这等于几乎没有完成分级淘汰。
`current_status.md` 已有 1,933 行，顶部仍是 09-09 状态，而 09-10 Sprint 29/30 在其他文档顶部声明为最新。
`handoff/reading_order.md` 仍写项目续跑、自进化、RL、Campaign“当前都是暂停实验方向”，但生产配置实际开启
`instance_native_autonomy=true`。`manual_stable_core.md` 又写同时最多两个实例，而当前 canonical native 文档与配置允许
资源自适应 1–5 个实例。接手模型即使遵守阅读顺序，也会得到互相冲突的运行真相。

## 应保留、合并与退役的边界

这是一份迁移建议，不是已执行的删除清单。

| 处置 | 内容 | 理由 |
|---|---|---|
| 保留 | 领域执行 Event、浏览器 Worker、分子/MD 真实实验、外部源码/PDF 获取、领域报告渲染 | 已产生真实可核验产物 |
| 保留 | Evidence/Claim 真值门、Artifact hash、Receipt、Issue、隔离 Candidate 与 rollback | 负责“不能编结果”的底座 |
| 保留 | LLM adapter/API 使用账、模型输出原文 | 认知与成本审计必要 |
| 合并 | Application Job、TaskInstance、native pending state | 一个 WorkItem 身份、一个状态机、一个继续执行者 |
| 合并 | MindEvent、Event Fabric Event、event_pipeline/event_decisions | 一个 Event envelope；其余只能是可重建投影 |
| 合并 | trajectory、IterationReceipt 中重复的动作/结果字段 | Receipt 记项目事实，LearningObservation 引用 Receipt，不双写不同结论 |
| 收窄 | 187 Event registry | 分为少量认知 Event、流程 Event、工具原语；旧名字只在迁移适配层存在 |
| 退役生产入口 | Campaign、Research Loop、cron、automatic iteration、self-heal、continuous policy loop | 只留离线 benchmark/迁移读取，不得拥有项目 continuation |
| 退役 | 旧 GUI/Modern GUI、多套 TUI 状态读取器 | 前端只读统一投影，不直接写内部 JSONL |
| 归档后删除 | 重复 Candidate/Episode 生成物、旧 epoch、过期缓存和无引用兼容脚本 | 先建立引用清单和不可逆归档，不能在本阶段直接删 |

## 目标最小核心

目标不是“把 187 个 Event 换成另一批 Event”，而是只保留九个清楚职责：

1. **Channel Adapter**：GUI/TUI/QQ 只收发，不决定业务路径。
2. **WorkItem**：一次用户请求或一次自主动作的唯一身份；Project 只保存长期目标与进度。
3. **Event Envelope**：唯一事件事实，状态迁移 append-only；Summary 是终态的一部分，不是第二本账。
4. **Cognitive Deliberator**：在高熵节点调用 LLM；复杂目标至少经过事实理解、反方/缺口、可证伪行动三次独立丰富。
5. **Selector**：基于目标、证据、成本和冲突选下一 Event；允许 LLM 提议，代码负责白名单和授权边界。
6. **Executor**：只执行已选择 Event；Harness 负责依赖、超时和工具真值，不负责项目策略。
7. **Verifier**：产物、Claim、外部副作用、指标与失败责任的确定性验证。
8. **Learning**：外部主动学习与 Partner 自进化是两种 LearningObservation；必须引用真实缺口/Issue，并证明改变后续动作。
9. **Projector**：GUI/TUI/QQ 从同一事件事实生成不同密度的展示；通知策略不能改变任务成功定义。

### 三条黄金链路必须分开通过

1. 项目推进：建议先用 02，目标是“读上一 Receipt → LLM 三段审议 → 做一个新分子实验 → 指标验证 → 新 Receipt”。
2. 外部主动学习：建议用 04，目标是“项目知识缺口 → LLM 查询/选源/反驳 → 真实源码与论文 → adoption Candidate →
   后续业务动作明确消费”。
3. Partner 自进化：建议用 05，但输入必须是 Partner 自身真实 Issue，目标是“Issue → 因果假设 → 最小代码 Candidate →
   隔离 baseline/candidate → 回归/critic → reject 或可回滚 canary → 后续业务效果”。

三条链路各自成熟前不相互自动触发。特别是“项目失败”不能默认等于“需要修改 Partner”；先区分业务负结果、知识缺口、
环境问题、交付问题和框架缺陷。

## 单向收敛实施顺序

1. **冻结与可复现**（当前已完成运行冻结）：保存本窗口、建立三条 golden trace 和失败 fixture。
2. **统一成功语义**：先解决“后台不通知 ≠ 项目失败”，明确 execution、verification、publication、notification 四个正交状态。
3. **统一身份和状态**：选择 WorkItem/Event/Receipt 三个权威对象；其他账本改为只读投影，禁止双向回写。
4. **抽取最小认知内核**：把三次意图丰富、LLM proposal/critic、停止/转向判断放进一个可测试模块；删除固定模板里的伪思考。
5. **一次只迁一条黄金链**：02 项目推进 → 04 外部主动学习 → 05 自进化；每条都用真实项目和用户可读结果验收。
6. **切断旧 continuation owner**：确认新链可恢复后，再从生产 registry/入口移除 Research Loop、Campaign/cron/self-heal 兼容路由。
7. **前端最后收口**：GUI/TUI/QQ 只消费统一 projection；不再为修前端而改变运行语义。
8. **受控恢复**：先单实例、单 WorkItem；成功与失败均可解释后再扩到动态多槽。不得直接恢复当前五实例自动长跑。

## 明确未宣称的事项

- 未宣称 Partner 当前已实现成熟主动学习、自进化或持续项目改善。
- 未宣称 125 次模型调用产生了 125 次有效思考；调用量与决策贡献必须分开统计。
- 未把真实生成文件等同于业务成功，也未把 delivery 合同冲突等同于领域 Event 无效。
- 尚未删除任何旧模块、账本或 Candidate；退役必须经过引用审计、fixture 和迁移回归。
- 尚未修复 P0 合同冲突；这是下一阶段第一个代码变更，而不是本审计内的隐式修补。

## 当前操作状态

`partner-instance-native.service` 保持 inactive。恢复前至少必须完成：持久 pending 状态归约、P0 成功语义修复、
单实例 golden trace 回归，以及确认旧 `partner_control.py pause` 会写入当前 native pause 真值。否则直接重启只会续上原失败振荡。
