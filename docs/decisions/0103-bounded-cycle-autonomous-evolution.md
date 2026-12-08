# ADR 0103：两轮项目周期后的固定自主自进化

日期：2026-09-14。状态：实现与02/03监督试点验收完成；尚未证明无人值守稳定。

用户要求前期自动发现 Partner 自身问题，而不是等待用户提供 bug。一次授权请求运行两轮真实项目工作，完成消息/PDF及经验、成长、习惯更新，再固定执行一次有界自进化，最后停止。

## 执行合同

- ApplicationService 接受 `execution_constraints.evolution_cycle=true`，保留 LLM 语义项目选择，创建 `project_cycle` Job。
- 父 Flow 顺序运行两个 `project_cycle_round` 子 Flow、结果分析、消息审核/交付、PDF 子 Flow、交付 ACK、三类记忆更新、证据冻结、`autonomous_evolution` 子 Flow和结束记录。
- 子 Flow 与父 Flow共用唯一 Job 和调度所有权，运行时保存 context、parent/child ID、原目标与终态；Event只提出子流程请求，不递归调用其他Event。没有独立Campaign、cron或轮询消息触发器。
- 第二轮明确读取第一轮产物和分析；失败作为证据返回，不假称完成。报告失败和ACK缺失进入周期审计；它们不能阻止自身缺陷被检查。
- 成长/习惯更新默认 candidate，不能从一次成功激活永久能力。
- 同一Job的不同Flow发送使用独立outbound文件，避免旧sent文件冒充新ACK。

## 自进化合同

按关联ID收集本周期原始证据，模型制定源码阅读计划，机器读取，模型对13方面逐项审计并独立反驳，然后设计改动与预期。新复现测试经独立审查后冻结，再生成候选。

两个候选版本使用同一份冻结源代码、测试和预期；机器运行真实pytest两臂，核对匹配回执，并逐项判断 expected effect 的 met/unmet/unknown。失败日志交给模型形成第二版修改；不能通过改测试或降门来晋升。

严格隔离工具仍是 `runtime/matched_execution.py`。新增测试仅写冻结实验目录，不改生产测试。sanity fallback不参与新路径。初期候选范围为最多三个Partner Python源文件；治理、评测器、EventFabric、当前自进化基础设施禁止自动修改。

匹配测试与全部预期通过才允许进入激活阶段。`evolution_apply=true`明确授权时，先跑候选完整tests，核对生产源码未漂移，串行应用并保留rollback目录。文件应用只记 `source_applied_pending_reload`；实际进程加载与运行证明之前绝不标 `production_effective=true`。监督者负责核验候选激活和必要恢复。

## 审计位置

`partner_workspace/state/cycles/<job_id>/`保存两轮、报告、交付回执、记忆、sealed_cycle、completion；`evolution/`保存每个Event的prompt、结果、冻结源、测试、patch、比较、分析与治理记录。

## 当前验证边界

静态代码和聚焦回归不代表生产闭环。02/03各一次实际运行结果在操作记录中追加，失败和监督修复分别记账。不得将“完整运行”描述成“所有候选都改善”，也不得将shadow测试通过描述成已加载生产。

## Event 顺序与所有权

### project_cycle / 1.0.0

| node_id | Event | 前置节点 |
|---|---|---|
| `round_one` | `cycle.round_request` | 入口 |
| `round_two` | `cycle.round_request` | round_one |
| `assess` | `cycle.assess` | round_two |
| `notify` | `presentation.notification_decide` | assess |
| `compose` | `presentation.message_compose` | notify |
| `message_critic` | `presentation.message_critic` | compose |
| `deduplicate` | `presentation.message_deduplicate` | message_critic |
| `send` | `delivery.send_text` | deduplicate |
| `text_ack` | `cycle.delivery_settle` | send |
| `report` | `cycle.report_request` | text_ack |
| `report_ack` | `cycle.delivery_settle` | report |
| `experience` | `cycle.memory_update` | report_ack |
| `growth` | `cycle.memory_update` | experience |
| `habit` | `cycle.memory_update` | growth |
| `seal` | `cycle.seal` | habit |
| `evolve` | `cycle.evolution_request` | seal |
| `finish` | `cycle.finish` | evolve |

### project_cycle_round / 1.0.0

| node_id | Event | 前置节点 |
|---|---|---|
| `recall` | `memory.context_recall` | 入口 |
| `inspect` | `project.state_inspect` | recall |
| `plan` | `project.plan_propose` | inspect |
| `execute` | `project.action_execute` | plan |
| `verify` | `project.outcome_verify` | execute |
| `reflect` | `project.outcome_reflect` | verify |

### autonomous_evolution / 1.3.0

| node_id | Event | 前置节点 |
|---|---|---|
| `collect` | `autoevolution.collect` | 入口 |
| `read_plan` | `autoevolution.read_plan` | collect |
| `sources` | `autoevolution.sources` | read_plan |
| `audit` | `autoevolution.audit` | sources |
| `counter` | `autoevolution.counter` | audit |
| `design` | `autoevolution.design` | counter |
| `reconsider` | `autoevolution.read_plan` | design |
| `sources_extra` | `autoevolution.sources` | reconsider |
| `design_confirm` | `autoevolution.design` | sources_extra |
| `tests` | `autoevolution.tests` | design_confirm |
| `test_review` | `autoevolution.test_review` | tests |
| `test_repair` | `autoevolution.tests` | test_review |
| `test_confirm` | `autoevolution.test_review` | test_repair |
| `test_repair_2` | `autoevolution.tests` | test_confirm |
| `test_confirm_2` | `autoevolution.test_review` | test_repair_2 |
| `freeze` | `autoevolution.freeze` | test_confirm_2 |
| `candidate_1` | `autoevolution.candidate` | freeze |
| `critic_1` | `autoevolution.critic` | candidate_1 |
| `isolate_1` | `autoevolution.isolate` | critic_1 |
| `baseline_1` | `autoevolution.baseline` | isolate_1 |
| `candidate_run_1` | `autoevolution.candidate_run` | baseline_1 |
| `compare_1` | `autoevolution.compare` | candidate_run_1 |
| `analyze_1` | `autoevolution.analyze` | compare_1 |
| `candidate_2` | `autoevolution.candidate` | analyze_1 |
| `critic_2` | `autoevolution.critic` | candidate_2 |
| `isolate_2` | `autoevolution.isolate` | critic_2 |
| `baseline_2` | `autoevolution.baseline` | isolate_2 |
| `candidate_run_2` | `autoevolution.candidate_run` | baseline_2 |
| `compare_2` | `autoevolution.compare` | candidate_run_2 |
| `analyze_2` | `autoevolution.analyze` | compare_2 |
| `decision` | `autoevolution.decision` | analyze_2 |
| `release` | `autoevolution.release` | decision |
| `record` | `autoevolution.record` | release |

## Prompt 与测试输入契约

每个认知 Event 以本周期 `job_id/flow_id` 绑定的事实为输入，不靠用户提供故障描述。调查输入包括原始需求、两轮执行与验证终态、实际脚本/报告摘录、发送ACK、经验和成长/习惯状态以及当前源文件目录。`read_plan` 先说明文件选择理由，`sources` 再读取真实源码与行号；审计必须区分事实、假设、未知和反例。

`audit` 检查13方面，`counter` 独立检查替代解释并选择一个可复现的问题。`design` 先写因果假设、预期行为、反证条件、风险和回滚；每项预期绑定命名测试。`reconsider → sources_extra → design_confirm`仅在首设计无可证实改动时另查一次。`tests`读取目标函数实际接口，生成最小pytest复现及相关既有回归选择；`test_review`独立检查fixture与断言，只输出问题，不混写长代码。每次审查先在独立目录实际跑未改代码的fixture诊断，区分预期红灯与ImportError、mock不存在属性、数据格式错误。拒绝时`test_repair`按审查修正，`test_confirm`再次独立审查；必要时`test_repair_2 → test_confirm_2`再修正一次，最多两次。已通过则明确复用。仍不合格则不冻结、不应用。不接受mock被修复函数、按源码字符串或固定版本判断修复。

冻结源代码、测试和预期后才调用候选模型。候选只提交精确old/new片段，机器生成diff并应用隔离目录。两臂必须运行同一测试和输入。repair预期要求baseline失败、candidate成功；non_regression要求candidate继续成功。缺案例、跳过或环境错误均不能记为met。

`analyze_1`同时读取机器比较和真实日志，说明差距来自假设、补丁、fixture还是环境。第二次候选依旧对同一baseline修改；不能替换冻结测试、放宽预期。首版达标时第二版明确跳过；无合格结果时记录reject/inconclusive并保留证据，而非强造修复。

## 触发与停止

单次请求可显式传入 `evolution_cycle`。Application配置 `bounded_evolution_cycle.instances` 可以把试点实例的新项目请求默认放入本流程，`apply`控制候选源代码应用，`action_seconds`控制每轮动作预算；显式请求约束优先。这个开关本身不创建Job。普通问答和已有专门域Flow沿原路处理。

`finish`之后没有第三轮调度。监督验收独立核验两轮实质产物、两种渠道ACK和真实对照执行；父Flow终态本身不代表这些要求全数满足。失败不得被最终汇总中的“已收口”掩盖。


## 无需改动也必须验证

`no_change=true`必须说明真实verification_files和non_regression行为预期；不能用历史文字、源码关键字、监督者恢复记录证明代码正确。测试同样经历预检、审查、冻结。baseline_1在冻结的当前源码上运行行为测试；没有补丁就不伪造candidate，候选节点显式skipped，compare_1只有实际exit_code=0且全部预期属non_regression才给no_change_verified。该结果不是改善，也不是生产晋升；record分别保存real_experiment_executed和no_change_behavior_verified，避免混淆。

本周期supervised_cycle_recovery是Codex人工恢复，不是Partner自动兜底能力；模型设计必须读实际代码，不得把这些监督记录当常驻机制。


## 本次发布事实

流程代码已加载，02/03新项目请求已开启默认两轮周期；全部试点Job停止。02匹配实验四项修复和两项不回归通过，但全量回归33项失败，候选未应用；03经51项真实当前行为/相关回归验证后保持no_change。测试契约曾由Codex监督修正、独立审查，不能说本次测试生成已经完全自主。详细事实、原始失败和全部人工恢复边界见操作记录。
