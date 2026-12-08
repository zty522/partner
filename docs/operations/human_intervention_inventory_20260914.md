# 人工介入账本 — 两实例监督试点回顾 (2026-09-14)

> 本文档由 Hermes 整理，read-only 来源：
> - `docs/operations/bounded_cycle_evolution_20260914.md`（运行记录）
> - `docs/decisions/0103-bounded-cycle-autonomous-evolution.md`（合同定义）
> - `state/acceptance/bounded_cycle_20260914/final_acceptance.json`（验收结果）
> - `state/cycles/job_*/supervision_history/{1,2}/*`（监督快照）
> - `state/cycles/job_*/evolution/record.json`（自进化结果）
> - `state/cycles/job_*/completion.json`（周期完成声明）
>
> 原则：每条介入标"**人工恢复**"（codex 介入而非 Partner 自身）；真机制列在旁边做对照。
> Phase 1 不动 partner 代码。

## 0. 试点结果（避免任何夸大）

| 实例 | Job | decision | real_experiment_executed | production_effective |
|---|---|---|---|---|
| 02 | job_9ca31fa1242741de | validated_shadow | **true** | **false**（影子验证，不进生产）|
| 03 | job_b785a3a239384a21 | no_change_verified | **false** | false |

- `decision != complete`：02 是 "validated_shadow"（候选 2 通过隔离 pytest 两臂验证，但全量 33 失败未进生产），03 是 "no_change_verified"（验证当前源码行为符合预期，未提出代码修改）。
- `automatic_patch_applied: false`：**无 Partner 自动改动**进入生产。
- ADR 0103 明确：试点结束"不证明无人值守稳定"。

## 1. 人工介入逐项账本

每条按 ADR 0103 描述的 Event 顺序列出。**类型**列标记 [A]rtificial（人工恢复，codex 介入）/ [M]echanism（Partner 真机制，标记 [M] 但 partner 当时没做 / 没做对）。

### 1.1 cycle 入口（提交前）

| # | Event / 阶段 | 输入缺了什么 | 模型具体判断错在哪 | 已有自动机制为什么没处理好 | 类型 |
|---|---|---|---|---|---|
| 1.1.1 | `service.submit` 入口（02 首次提交）| 无 | `validate_constraints` 内部漏 `import`，入口对合法约束直接抛 `NameError` | `ApplicationService.submit` 是 hot path，**无 import 自检**，漏 import 不会在 unit 跑中暴露因为大多数代码路径没用这个 helper | [A] — codex 修复 import + 加补 test |
| 1.1.2 | `service.submit` 入口（02 第二次）| `intent_contract.route` 收到的是数组 `["project_iteration"]`，L23 sync return 校验 `route in {"direct_answer","project_iteration"}` 把数组直接判 not in | LLM synthesize 在某些会话里把 route 字段输出为 list（schema 没强约束为 string）| `intent_synthesize` prompt 没限定 `primary_route` 必须是字符串 | [A] — codex 增加枚举契约 + 结构修复调用 |

> **[M] 真机制应处理**：入口 schema 校验 + 字段类型约束；应该由 `JobRecord` 构造时 enum check + schema 严格化完成，不需要 codex 介入。**当前 partner 入口仍接受 `route=数组` 通过 schema check**。

### 1.2 project_cycle_round × 2（02 业务轮）

| # | Event | 输入缺了什么 | 模型具体判断错在哪 | 已有自动机制为什么没处理好 | 类型 |
|---|---|---|---|---|---|
| 1.2.1 | `round_one`（02）| 无 | **正确**：composite 公式反推 + 1000 次扰动落盘 4 文件，2 JSON sha256 核验通过 | — | [M] |
| 1.2.2 | `round_two`（02）| 监督 hist1 时 round_two 数据**根本不在输入里**（input truncation）| reflect 节点在输入中**被截断在 'rerank_top5 因纳入 V8_009 (B04) 出现交集…'，**后面还有 supported/rejected/unknown 条款看不到 | `EventFlowRunner.run_ready_node` 用 `event_facts(params, max_chars=18000)` 限 18k，但 `reflect` 输出本身超过 18k | [A] — codex 重新读 flow 原始 record |
| 1.2.3 | `round_one`（03）| 无 | **正确**：真 import write_json + 多线程并发，runs.jsonl 落 16629 行，pid-only tmp 命名问题被真证伪 | — | [M] |
| 1.2.4 | `round_two`（03）| 输入中 C2 计划在 'target' 处截断 | 模型设计了 C1/C2/C3 三个实验，C1 跑完，C2 副本 baseline 1325 次写失败、candidate 0 次，但**收尾超时 90s 后没 resume** | `background_actions` 设了 5s 后台重 poll，但**超时不回填结果**，flow 卡在 waiting_task_id 不动 | [A] — codex 看到部分产物就 accept |
| 1.2.5 | `assess`（02 首次）| round_one + round_two 全 inputs | 模型**短输出**后没续写，`next_event_candidates` 字段没产生第二轮/交付节点候选 | `assess_next` prompt 没强制 `next_event_candidates` 非空 | [A] — codex 修正：assess 不能只评估已观察节点，必须看 contracts / events 全表，给出"本轮已完成"还是"缺什么"判断 |
| 1.2.6 | `assess`（03 首次）| round_one + 部分 round_two | 同样 short output，丢 `report` + `evolve` 链 | 同上 | [A] — 同上 |

> **[M] 真机制应处理**：`assess_next` 应在 short output / 缺 next_event_candidates 时**自动重试或 fallback**到"按 contract 推断下一节点"，而不是直接终态标 `route=continue_project` 但没有 candidates 留下。

### 1.3 message / PDF / 交付

| # | Event | 输入缺了什么 | 模型具体判断错在哪 | 已有自动机制为什么没处理好 | 类型 |
|---|---|---|---|---|---|
| 1.3.1 | `presentation.message_compose`（02 + 03）| 无 | 02 写"v8_23_candidate_analysis"模式化短文，没具体写 round_one 落盘 4 文件 + round_two 数据缺失 | `message_compose` 拿到所有 flow_outputs，但**没强制 prompt 要求回引 flow_outputs 关键 sha256** | [A] — codex 看 schedule 调整 |
| 1.3.2 | `presentation.visual_plan`（02 + 03）| 真实 JSON 数据 | 模型**猜数据路径/参数**：`fig_path="output.png"` / `data="column 1: value"`，err 字段当数值分布 | `visual_plan` prompt 没列"available option_ids" + "required fields per option"，LLM 自由发挥 | [A] — codex 改：从完整实际文件预生成 17 个真实可执行 option，LLM 只选 `option_id` + 写 caption |
| 1.3.3 | `presentation.message_critic` | 无 | audit 节点单次 prompt **236257 字符**导致 DirectAPI 连续 hard timeout 90s×3 | `message_critic` 输入不限 token 长度，且每次重试**重新调模型** | [A] — codex 把 input 切分到约 6 万字符，**保留原 prompt 完整副本**到 `context_history/audit_before_budget.prompt.txt`，未伪称原 prompt 成功 |
| 1.3.4 | `presentation.message_critic` retry 循环 | 同上 | 重试**从头跑** fact_audit，已完成的事实审计结果不缓存 | `message_critic` 第 88-180 行 retry 循环每次新建 dict | [A] — codex 加 checkpoint：同 flow_id + node_id + input fingerprint 的事实审计可复用 |

> **[M] 真机制应处理**：
> - `message_critic` 必须有 token budget 限 + checkpoint 复用机制（已实现：line 142-148 已有 `recovery_history` 检索，但**只对 candidate_message 缓存，**没缓存 fact_audit 结果）
> - `visual_plan` 应要求 model 输出 option_id + 必填字段，不允许自由写路径

### 1.4 autoevolution.autonomous_evolution（02 + 03 都跑）

| # | Event | 输入缺了什么 | 模型具体判断错在哪 | 已有自动机制为什么没处理好 | 类型 |
|---|---|---|---|---|---|
| 1.4.1 | `autoevolution.collect` | 周期 evidence 集 | 正常 | — | [M] |
| 1.4.2 | `autoevolution.read_plan` | 02 阶段：模型**返回仓库内绝对路径** `~/partner/partner/...` | 旧 sources 静默丢弃后**错误称"已读取"** | `read_plan` 没 resolve 后验证仓库边界、没归一为相对路径 | [A] — codex 改：resolve 后验证 + 归一化相对路径；空 readable 时明确失败 |
| 1.4.3 | `autoevolution.sources` | 同上 | 同上 | 同上 | [A] — 同上 |
| 1.4.4 | `autoevolution.design`（02）| 已读源码 | 模型**仍在未读实现的条件下**设计已存在的校验逻辑，并把"说明文字/测试路径"塞进 `target_files` | `design` prompt 没强制要求：先 `read_plan` + `sources` 真实读完函数 + 读本地被调用函数，再设计 | [A] — codex 加 `target_source_probe.json`：按实际函数名读完整函数 + 被调函数 |
| 1.4.5 | `autoevolution.tests`（02 多次）| 已冻结 baseline | LLM 在 8192 / 16384 length 被截断 | LLM 用 `MiniMax-M3` 调思考模式导致 32k output 被截 | [A] — codex 对 benchmark/candidate 序列化**禁用额外 thinking**，但 investigation/audit 仍用原 |
| 1.4.6 | `autoevolution.test_review` | LLM 写的 fixture | LLM 写 `sys.modules['partner.foo'] = Mock(...)` 这种**内部机制副本** | `test_review` prompt 没明文禁止内部 mock 策略 | [A] — codex 改 freeze：禁止 sys.modules 替换 + 所有 expectation 的 test_name 必须实际进入两臂选择 |
| 1.4.7 | `autoevolution.freeze` | 02 冻结前 | 正常（仅当 tests 6 个全过 + 13 audit aspects met 才冻结）| — | [M] |
| 1.4.8 | `autoevolution.candidate_1`（02）| 已冻结 baseline + test | LLM 提了 patch（reason 写"Retry prompt must surface available evidence_id"等）| `candidate_propose` prompt 没收紧 `target_files` 必须是精确可修改源码路径，**允许 text-only patch** | [A] — codex 标 `inconclusive` + `expectation_results` 全 `unknown` |
| 1.4.9 | `autoevolution.isolate_1`/`baseline_1`/`candidate_run_1`（02）| 候选 1 是 text-only | 正常 — 隔离 pytest 跑两臂，但 `improved=false`（baseline 4 失败 + candidate 0 失败 但 reproducible=否）| — | [M] |
| 1.4.10 | `autoevolution.candidate_2`（02）| analyze 反馈 | LLM 出 2 候选，**所有 4 repair + 2 non_regression 期望 met** | — | [M] |
| 1.4.11 | `autoevolution.compare_2`（02）| 实验结果 | `improved=true, regression_passed=true`，4 repair met, 2 non_regression met | — | [M] |
| 1.4.12 | `autoevolution.analyze_1`（02）| 候选 1 失败 | 写第二版修改方向 | — | [M] |
| 1.4.13 | `autoevolution.decision`（02）| 对照结果 | `selected_attempt=2, decision=validated_shadow` | — | [M] |
| 1.4.14 | `autoevolution.release`（02）| decision 状态 | `release.status=rejected_full_regression`（**全量 33 failed 仍存在**），正确**没**降低门槛 | `release` 节点 query 全量 pytest 失败数；**这是 partner 真机制 work 的证据** | [M] ✓ |
| 1.4.15 | `autoevolution.decision`（03）| 仅 `current_behavior_tests` 51 passed | LLM 提 `no_change=true` 并真实**不写 patch**（这是 honest 行为）| — | [M] ✓ |
| 1.4.16 | `autoevolution.no_change_validation`（03）| 51 个 behavior test 全部 frozen current-code 跑通 | LLM 把 `test_cycle_visual_plan_no_executable_options_aborts_before_retry` 等 3 个 expectation 落到真实测试名 | — | [M] ✓ |
| 1.4.17 | `autoevolution.release`（03）| 03 record: `not_applied, production_effective=false` | 正确不应用任何东西 | — | [M] ✓ |

> **[M] 真机制 work 的部分**（自主完成，无人工）：
> - `autoevolution.collect / read_plan / sources / audit / counter / design / tests / test_review / freeze / candidate / critic / baseline / candidate_run / compare / analyze / decision / record` 节点按 ADR 0103 顺序跑通
> - 02 候选 2 隔离实验 `experiment_35ec1f724aed407398ce3d7fed699d5a` 真跑通：baseline 4 失败 + candidate 54 全过，4 repair + 2 non_regression 全 met
> - 03 no_change_verified 真跑通 51 个 behavior test frozen
> - 全量 33 failed 门禁**没**被降低 — `release.status=rejected_full_regression`

### 1.5 supervision 元层

| # | 监督者 action | 描述 | 类型 |
|---|---|---|---|
| 1.5.1 | bounded_business_snapshot | 监督者写"两轮真实执行中，只有第一轮数据被提供"诊断总结 | [A] — codex 单独写 14kB 评估 |
| 1.5.2 | own_partial_artifacts | 监督者独立收集 02 子 Flow 部分产物，不依赖模型 self-report | [A] |
| 1.5.3 | every_row_numeric_chart | visual_plan 报错行级验证，**不**只验 status | [A] |
| 1.5.4 | supervisor_live_writer_probe | 监督者**独立 import** production `partner.runtime.action_execution.write_json` 8线程×30次共 240 次，记录 77/163 结果 | [A] — 明确"监督者证据，不冒充实例自身实验" |
| 1.5.5 | flow_3a7302c2fc464e61 / flow_3e75439813544931 / flow_38267019da6d407a (4 个 self_evolution flow) | 之前轮次（不在本次试点）的 self_evolution 4 个 flow 全 `completed status=inconclusive`，原因：`baseline` / `candidate_run` 跑不了 sandboxed isolated execution | [A] 残留 — **不是本次试点**留下，是更早 |

> **关键边界**：1.5.4 / 1.5.5 等监督记录**明确写在 `context_history/`** 隔离目录，不混进生产 source tree，**partner runtime 不会自动调用**。ADR 0103 末段："本周期supervised_cycle_recovery是Codex人工恢复，不是Partner自动兜底能力；模型设计必须读实际代码，不得把这些监督记录当常驻机制" — 已在 ADR 落实。

## 2. 真机制（[M]）vs 人工恢复（[A]）汇总

### 2.1 真机制 work 的 [M] 项（partner 自动完成）
1. `service.submit` 接受 channel="qq" + 真 sender_id + 真 persona_hint 入队（修正后）
2. `INTENT_FLOW` 三段 LLM 审议 + dispatch_target 路由（修正后）
3. `_enqueue_outbound_text` 写 outbound 文件 + qq_bridge notification_poller 真投递（修正后）
4. `project_cycle_round` 6 节点链 INTENT_FLOW → recall → pre_iteration_reflect → inspect → plan → execute → verify → reflect
5. `assess_next` 6 选 1 路由（continue_project / active_learning / self_evolution / waiting / report / complete）
6. `continuation_propose` spawn 下一轮 PROJECT_ITERATION 形成多轮迭代
7. `autoevolution.*` 17 个节点完整链路：02 跑出 4 repair + 2 non_regression 全 met，03 跑出 51 个 behavior test 全过
8. `release` 节点看全量回归：02 全量 33 failed → `rejected_full_regression` 正确**不**晋升；03 no_change → `not_applied` 正确不应用
9. `matched_execution` 严格隔离 pytest 两臂 + JUnit + sha256 收据
10. `catalog` 自动 build 77 events 含 evolution 系列
11. `freeze_boundary` 阻止 self_evolution 改 governance / catalog / _llm.py / matched_execution
12. `proximity_check` 防重复 fix（score 0.55 阈值）

### 2.2 人工恢复的 [A] 项（codex 必须做，partner 不会做）
- 1.1.1 入口漏 import
- 1.1.2 intent route 数组类型
- 1.2.5/1.2.6 assess 短输出丢候选
- 1.3.1 message 没回引 flow_outputs
- 1.3.2 visual_plan 猜路径
- 1.3.3 message_critic 24 万字符超时
- 1.3.4 message_critic fact_audit 不缓存
- 1.4.2/1.4.3 read_plan/sources 绝对路径静默丢
- 1.4.4 design 在未读实现时设计
- 1.4.5 tests 32k 截断（disabled thinking）
- 1.4.6 test_review 允许 sys.modules mock
- 1.5.1-1.5.4 监督者自检

### 2.3 [A] 项中 partner runtime 应有但缺的真机制

按"原本应能自动完成但当前不是"分组（**这是后续 Phase 2/3/4 的修复目标**）：

| 缺陷 ID | 描述 | 应有机制 | 当前状态 |
|---|---|---|---|
| B-1 | `validate_constraints` 漏 import | 入口 schema 校验 + 类型严格化 | 缺 |
| B-2 | intent_synthesize route 字段类型 | synthesize schema enum check | 缺（接受 list）|
| B-3 | assess_next short output | 缺 candidates 时 fallback 推下一节点 | 缺 |
| B-4 | message_critic fact_audit 不缓存 | checkpoint 复用 (line 142 已有部分）| 半 |
| B-5 | visual_plan 自由路径 | 强制 option_id 必填 | 缺 |
| B-6 | read_plan/sources 绝对路径 | resolve + 归一 + 空 readable 失败 | 缺 |
| B-7 | design 允许未读源码设计 | 强制 read 完成后 design | 缺 |
| B-8 | tests MiniMax 32k 截断 | 测试生成禁用 thinking | 缺（要外部设）|
| B-9 | test_review 接受 mock partner | 禁止内部 mock | 缺（已部分改 freeze）|
| B-10 | 监督层 6 选 1 路由 `next_event_candidates` 可空 | 缺候选时 route=report 或 fail-loud | 缺 (F3 兜底) |
| Q-1 | `assess_next` 总是给 `route=continue_project` 标 `continuation_kind='remediation'` + `business_delta=False`, 不区分 verify 是否成功 (F3 测试 pinned) | 真机制 work, 但 remediation 标签语义可疑 | 接受, Phase 3 待评估 |
| Q-2 | `assess_next` 写 `value` 引用传递 — 在 retry 内修改 value 同时改写 value['primary_route'], 与 LLM 输出 JSON 字段命名冲突风险 | 真机制 work, 但代码模式有副作用 | 接受, Phase 3 待评估 |

## 3. 计划

- **Phase 2**（固定回放）：把 [A] 缺陷里的"纯机制"组（除监督层）做成 8-10 个固定回放 case `REPLAY_CASE_<id>`，声明预期行为、添加 failing unit test、**不允许放宽**。
- **Phase 3**（33 失败）：按 file 分组查 traceback 分类，**不**对所有 33 个都做（regression 本来就有"isolated experiment 没带历史"等保留性失败）。
- **Phase 4**（离线回放）：跑 Phase 2 全部 case，记录 event trace / prompt / source version / test hash / expected vs actual / 决策。
- **Phase 5**（真实周期）：选 02 或 03 跑一次带 business round 完整 bounded cycle，**绝不**手动改测试或裁决，依赖真接口 + 真 pytest + 真 ACK。完成后停止并报告未验证能力。
