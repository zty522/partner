# Event 接口契约（Event Interface Spec）

状态：active（2026-10-08 起作为共享事件池的强制契约；2026-10-09 增补发动机事件池）
适用：`partner/events/*.py` 中所有 `EventDefinition`；flow 拼接只允许使用本规范定义的事件。

## 事件（积木）的统一接口

每个 EventDefinition 拥有固定形态：

| 字段 | 约定 |
|---|---|
| name | `命名空间.动词`（如 `supervise.snapshot`、`autoevolution.design`） |
| handler(ctx, params) -> result dict | 输入 `params`（dict），输出统一 result |
| 输入 | 只读 `params`：`{regression_mode, target, round_records, messages, pdfs, expectations_path, current_state, ...}`；事件不读 flow 私有变量 |
| 输出 | 统一 result：`{ok, status, summary, path/files?, semantic_output}` |
| semantic_output | JSON 契约（见下），后续事件只依赖 semantic_output，不解析内部中间文件 |
| 副作用 | 只写自己的命名空间目录（`state/supervision/<job>/`、`state/evolution_regression/<job>/` 等），不写他人目录 |
| 幂等 | 同参重跑写同一路径、覆盖一致；无回归模式时跳过（status=skipped）零副作用 |

## 监督事件池（supervise.*，本次新增）

| 事件 | 输入（params） | semantic_output | 副作用 |
|---|---|---|---|
| supervise.expectations_load | `expectations_path`（默认 docs/expectations/system_quality.md） | `{expectations_path, version, dimensions:{dim:{title, checks:[{id, expectation}]}}, loaded_at}` | 无 |
| supervise.snapshot | `target`('round'/'messages'/'pdf')、`round_records`/`messages`/`pdfs` 路径列表、`expectations_path`、`round` | `{target, verdicts:[{dimension, check_id, ok, evidence, note}], uncovered_aspects:[str], overall, artifact_count, model_usage}` | 写 `state/supervision/<job>/snapshots/<target>_<round>.json` |
| supervise.synthesize | 无（读本 job 全部快照） | `{snapshot_count, gaps_by_dimension:{dim:[{check_id, evidence, note, source}]}, uncovered_aspects:[str], has_gaps, overall}` | 写 `state/supervision/<job>/snapshots/synthesis.json` |
| supervise.expectations_update | 同 synthesize | `{applied, new_version?, added:[{dimension,id,expectation}], reason}` | 写回期望文档（version+1，history 保留） |
| supervise.objective_plan | `current_state`（可选） | `{goal, plan:[{priority, action, target_files, verification, expected_effect}], route_note, model_usage}` | 写 `state/supervision/<job>/objective_plan.json` |

## 回归事件池（autoevolution.trigger/track/benchmark_gate）

| 事件 | 输入 | semantic_output | 副作用 |
|---|---|---|---|
| autoevolution.trigger_regression | `regression_mode`、`regression_instance`、`regression_project`、`regression_message` | `{ok, status, job_id?, instance, request_id, project_id, message}`；非系统模式 `{status:"skipped"}` | 写 `state/evolution_regression/<job>/regression_job.json` |
| autoevolution.track_regression | `regression_mode` | `{status, job_id?, terminal?, regression_rounds?, regression_messages?, regression_pdf?, error?}`；超时 status=timeout | 写 `state/evolution_regression/<job>/regression_evidence.json` |
| autoevolution.benchmark_gate | `benchmark_suites`（可注入） | `{gate_passed, results:[{suite, passed, tail}]}` | 写 `<working_dir>/benchmark_gate.json` |

## 自进化既有池（autoevolution.* 摘要，供拼接用）

| 事件 | semantic_output 关键字段 |
|---|---|
| autoevolution.collect | `{evidence_refs, rounds, messages?, pdf?, nodes, regression_messages?, regression_pdf?}` |
| autoevolution.audit / counter | `{issues_review:[{id, verdict, evidence, cause}], selected_issue?}` |
| autoevolution.design | `{no_change, target_files[], verification_files[], expectations[], design_rationale}` |
| autoevolution.tests | `{test_code, target_files, verification_files, red_baseline_confirmed}` |
| autoevolution.freeze / release_baseline | `{baseline_sha, frozen}` |
| autoevolution.attempt_controller / decision | `{attempt, budget_exhausted, accepted?}` |
| autoevolution.apply_source / runtime_reload | `{applied_files[{path, sha256_before, sha256_after}], runtime_status}` |
| autoevolution.runtime_verify | `{all_ok, verifications[{name, passed, evidence}]}` |
| autoevolution.rollback / rollback_verify | `{rolled_back_files, restored}` |
| autoevolution.record | `{experiment_path, promotion_decision, production_effective}` |

## 发动机事件池（autoevolution.engine_continue，2026-10-09 新增）

| 事件 | 输入（params） | semantic_output | 副作用 |
|---|---|---|---|
| autoevolution.engine_continue | `intent_contract.execution_constraints`（`engine_id`/`max_rounds`/`engine_mode`/`engine_loop`/`evolution_apply`）、`regression_instance`、`regression_project` | `{engine_id, mode, rounds_run, max_rounds, continue_round, next_round_job?, production_effective, stopped, stop_reason, state_path}` | 写 `state/evolution_regression/engine/<engine_id>/engine_state.json`；继续时经 `scripts/messaging/partner_submit.submit` 投递下一轮（request_id=`eng<12hex>`，execution_constraints 带 `engine_loop/engine_id/engine_mode/engine_round/evolution_apply:True`），同源实例回投 |

闸门（确定性硬门，按序判定；用户控制文件优先）：
1. 用户控制 `engine_control.json`（同目录）：`{action:"stop"}` 立即停；`{mode:"learning_improvement"}` 切换下轮模式（方向盘）。
2. 预算：`rounds_run >= max_rounds`（默认 3）→ 停（budget reached）。
3. 收敛：连续 ≥2 轮无 `production_effective` → 停（no improvement）。
未停止则自动投递下一轮；`engine_state.json` 记录每轮 job_id / decision / production_effective / 续轮 job。

## 拼装规则（flow 是积木的拼接范式）

1. 每个 flow 节点 = 一个事件 + depends_on（前件）；禁止事件内嵌事件。
2. 共享 event 池：同一事件可出现在多个 flow（如 `autoevolution.design` 既用于
   AUTONOMOUS_EVOLUTION 也用于未来 LLM 组装路线）。
3. 输出依赖：后件只消费前件 semantic_output；缺前件产物的事件必须显式跳过（skipped）而非失败。
4. 范式（模板）：
   - 监督范式：`expectations_load → snapshot* → synthesize → (expectations_update) → objective_plan`
   - 修复范式：`objective_plan → design → tests → freeze → attempt_loop → apply_source → benchmark_gate → runtime_verify → (rollback)`
   - 回归范式：`trigger_regression → track_regression → collect → (监督范式)`
5. LLM 组装路线（已落地为软编排 v1，2026-10-10）：`objective_plan` 输出 `route_note`
   说明拟走的范式与事件顺序，运行时按白名单事件池动态展开 flow；白名单=本规范定义的
   DEFINITIONS。软编排机制见下节。


## 软编排（soft orchestration，v1，2026-10-10）

静态基线与运行时 LLM 调整并存：每个 `soft_orchestrated=True` 的 flow 启动时
使用设计好的基线图（保底可跑完）；运行中至多两次编排评估，LLM 对照共享事件池
白名单决定 keep / adjust / switch / redesign。

- 机制：
  - `EventFlowDefinition.soft_orchestrated`（新字段）与
    `EventFlowDefinition.build_from_sequence(event_types, ...)`（线性物化，
    depends_on=前序，node_id=事件短名，重复事件加后缀）。
  - `EventFlowController.apply_orchestration(state, current, proposed)`：纯状态
    转换。已完成事件按 **event_type 前缀对齐**（LLM 序列 node_id 与基线不同，
    事件类型是稳定契约）；丢弃已完成事件的 proposed 图被拒绝；ready 由新图
    depends_on 重算；definition_history 追加决策记录（可审计）。
  - `EventFlowController.validate_definition`：registry 同款校验（重复/缺依赖/
    无根/环/不可达）。
  - 运行时钩子：`EventFlowRunner._maybe_orchestrate`（runner.py），节点完成后
    触发。触发条件：首个节点完成 或 节点失败；每 flow 至多 2 次评估；assess
    异常或决策非法一律回退静态基线（fail-open）。
  - 评估消耗计入模型账本（purpose=orchestration_assess，deep 预算）。
- 事件池新增：`orchestration.assess`（LLM）→ `{action, reason,
  proposed_sequence?, target_flow?, route_note, whitelist_count}`。
- 已启用软编排的 flow：`content_read_reply` 1.0.0（新）、
  `learning_improvement_cycle` 1.8.0（local_learning 分支新增
  `active_learning.source_retrieve` 用户来源节点，无来源时 completed 空转不联网）。
