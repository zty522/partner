# 学习-自进化-迭代三链路改进方案（event/flow 级）

创建时间：2026-10-06
依据：job_c9896aac581a4144（wm_eval_probe）全链路事件证据 + 源码阅读
范围：主动学习实时读取与深度理解、自进化最后一公里、迭代单轮质量与轮间传承
状态：方案设计（hermes 已确认一致，含三点调整，2026-10-06）

---

## 0. 根因总览（每条都有事件证据）

| 方向 | 现象 | 函数级根因 |
|---|---|---|
| 主动学习"检索假" | source_retrieve 全是 file-evidence:// 本地缓存，外部 URL 未真正抓取 | source_retrieve（active_learning.py L52-99）依赖 adapter.search_web/execute_task，无网络则只有本地；抓取能力无 arxiv/pdf/GitHub 代码读取 |
| 主动学习"读得浅" | source_read 只输出 claims/quote_ids/limitations（摘录式） | source_read（L199-227）`sources[:3]` 只读 3 篇、read_verified(limit=6000) 节选、prompt 只要求提取主张引文，无"核心思想/方法/模型/可迁移点"结构 |
| 主动学习"无代码" | 全程无 GitHub 代码读取 | source_plan/source_read 均无代码来源类型与源码结构阅读 |
| 自进化最后一公里断链 | tests_review accepted=false（预检 FFF）→ freeze 不 ready → isolate/baseline/compare 全 skipped("frozen experiment unavailable") → apply no_attempt | skip（autonomous_evolution.py L1044-1046）`if not saved(ctx,'freeze').get('ready')` 一刀切；freeze 依赖 tests 通过；tests 生成质量差导致预检 infra error |
| 自进化失败无反馈 | attempt 一遇不可用即 terminal stop，没有用失败原因重生成候选 | attempt_controller 对 skipped 无回环；failure_analyze 存在但未驱动下一轮 tests 重生成 |
| 迭代单轮不完整 | 第 1 轮只做"数据准备"、第 2 轮产物又被 verify 拒，无一轮完整闭环 | action_execute 与 design.round_goal 无产物级绑定；outcome_verify 只回 verified=false+layers 布尔，拒绝原因藏在 execution 明细 |
| 迭代轮间传承是摘要级 | next_decide/round_design 只传 budget_guard 语义（route/reason）+ 动作签名，不传上一轮 action 产物清单/verify 拒绝明细/reflect lesson 全文 | iteration_next_decide（cycle.py L766-791）只取 design/verify/reflect 的 semantic_output 顶层；round_design（L444-448）的 previous 只取 budget_guard 语义 |

---

## 1. 方向一：主动学习 = 实时真实读取 + 深度理解 + 借鉴

### 1.1 改 `active_learning.source_retrieve`（events/active_learning.py）

**现状**：URL 收集后依赖 adapter 搜索/执行任务；无网络静默退化本地。

**改动**：
1. **真实抓取器**：对 primary_sources + download_plan 的每个 http(s) URL 直接 HTTP GET 抓取：
   - arXiv abs 页 → 自动补 pdf 并解析正文；GitHub 仓库 URL → 抓 README + 目录 + 关键源码（按语言识别）；官方文档 → HTML→文本
   - 成功：文本→本地缓存（external/literature/fetched/<sha256>.txt）→ 登记 sha256/bytes/final_url
   - 失败（404/超时/反爬）：**写入 failures 清单**（url+原因），**禁止**把本地缓存冒充该 URL 的来源
2. **代码来源**：source 记录加 `source_kind ∈ {paper, code, doc}`；code 类型保留原始文件路径与语言
3. **数量**：sources 上限从 3（source_read 处）提高到 8-10
4. **校验**：`if not sources and failures` → 返回 failed + failures（不再空手成功）

### 1.2 改 `active_learning.source_read` → 深度阅读输出"借鉴卡片"

**现状**：只输出 readings{url,claims,quote_ids,limitations}。

**改动**：prompt 与输出 schema 改为结构化**借鉴卡片（borrowable card）**：
```json
{
  "borrowable_cards": [{
    "source_url": "https://arxiv.org/abs/2305.14986",
    "source_kind": "paper",
    "core_idea": "一句话核心思想（解决什么问题、怎么解决）",
    "key_method": "关键方法/机制（不是引用原文，而是方法逻辑）",
    "model_usage": "用的模型/架构/数据规模（若适用）",
    "transfer_points": [{"to_what": "映射到本项目哪个组件（如 JEV 审计字段/验证协议/评估基准）",
                         "how": "具体怎么借鉴"}],
    "limitations": "局限与不适用处"
  }]
}
```
- 每篇输出**至少 1 张完整卡片**（不再是 20 词引文）
- 保留 quote 绑定校验（防止幻觉），但 quote 只是支撑证据，不是输出主体
- 代码来源：按"接口签名/核心实现逻辑/可复用模式"读

### 1.3 新增事件 `active_learning.transfer_mapping`

**作用**：把借鉴卡片**落成可执行的项目动作映射**（借鉴的最后一公里）。

**输出**：
```json
{
  "transfer_map": [{
    "from_source": "url",
    "target_component": "partner/.../jev_evaluate.py 审计字段",
    "action": "add applicability_conditions check",
    "expected_effect": "区分合规/越界的 world model 预测",
    "evidence_requirement": "需要真实外部硬标签或冻结控制集（沿用现有验收规则）"
  }],
  "conflicts": "与本项目现有设计的冲突点",
  "adoptable": true/false
}
```

### 1.4 flow 升级：`ACTIVE_LEARNING` 2.1.0 → 2.2.0

新节点序列（events/event_flows/builtins.py L175-180 基础上，在 read 后插入）：
```
recall → question → source_plan → retrieve → read
      → transfer_mapping(新) → crosscheck → synthesize → adoption → ...
```

---

## 2. 方向二：自进化最后一公里

### 2.1 改 `autoevolution.tests`（测试生成质量）

**现状**：生成测试在基线代码上跑 FFF / infra error → 被 tests_preflight 拒。

**改动**：
- prompt 强制：每个测试必须是**最小、可独立运行的验证用例**（固定 fixture + 明确断言），且**先验证基线预期**（baseline 行为先写进 expectations）
- 测试必须能在**隔离子进程**中 import-safe 运行（避免 repo 依赖污染）
- 输出增加 `baseline_expected`（基线当前行为断言），供 tests_preflight 判别"声明性红基线"（现有 validity_reconciled 逻辑的输入更完整）

### 2.2 改 `autoevolution.tests_preflight` / `tests_review`

**现状**：infra error 直接 blocking 拒绝。

**改动**：
- 分类细化：`infra_error`（import/环境问题）→ 自动生成修复提示并**进入 test_repair 循环**（不是终局）
- 对 `declared_behavioral_red_baseline`（声明的行为性红基线，合法）保持现有 reconcile
- accepted=false 时必须输出 `repair_hints`（具体哪个 import/断言失败）

### 2.3 改 `autoevolution.freeze`（降级冻结）

**现状**：freeze.ready 依赖 tests 通过；tests 被拒 → skip 全链。

**改动**：
- freeze 增加**降级路径**：tests_review 不通过但 candidate 有可执行 patch + 最小用例时，冻结 `ready=true, degraded=true, experiment_type=minimal_case`（用 candidate 自带最小用例作为隔离实验，不依赖完整 repo 测试套）
- `degraded` 实验在 attempt 中可跑 isolate→baseline→candidate_run→compare（基于最小用例），只是 compare 的判定证据等级标注 `minimal_case_evidence`

### 2.4 改 `autoevolution.skip`（autonomous_evolution.py L1044-1052）

**现状**：`if not saved(ctx,'freeze').get('ready')` → 一刀切 skipped。

**改动**：
- freeze 不 ready 时，若 freeze 有 `degraded` 实验 → 允许继续（不 skip）
- 只有完全无可用实验（无 patch 且无最小用例）才 skip，且 reason 细化到具体缺什么

### 2.5 改 `autoevolution.apply_source_handler`（L1707-1718）

**现状**：`isolate_<n>.ready` 为假 → isolate_unavailable / no_attempt。

**改动**：
- 接受 `degraded` 最小用例证据：`isolate.ready` 或 `isolate.degraded_ready` 任一为真即可进入 apply 路径
- apply 分两阶段：`dry_run`（副本上应用补丁+跑最小用例）→ 通过才 `applied`（写生产）
- 保持 rollback 链（已有）

### 2.6 打通失败反馈闭环

**现状**：attempt 遇不可用即 terminal stop，无回环。

**改动**：
- tests_review 失败/isolate 不可用的 `reason` + `repair_hints` 写回 attempt 上下文
- attempt_controller 在**有修复线索且未耗尽 max_evolution_attempts** 时，下一 attempt 用 repair_hints 重新生成 tests/candidate（利用已有 test_repair_v2 节点与两 attempt 循环）

---

## 3. 方向三：迭代单轮完整闭环 + 轮间内容级传承

### 3.1 改 `project.action_execute`（单轮完整交付）

**现状**：action 只做"数据准备"即停（执行器限制只允许 baseline 准备），design.round_goal 无产物级绑定。

**改动**：
- action 产物必须**逐条对应 design.round_goal 的可验证项**（输出 `goal_coverage`）
- 执行器放开：允许本轮完成"读取外部+产出设计文档/评估协议"类产物（配合方向一的真实读取）
- 输出增加 `artifact_claims`（每个产物的科学主张声明，供 verify 逐条核验）

### 3.2 改 `project.outcome_verify`（分层拒绝报告）

**现状**：输出 verified=false + verification_layers 布尔 + execution 明细（consumption_valid/rejected 等），但**拒绝原因没有结构化结论**。

**改动**：输出增加：
```json
{
  "verdict_report": {
    "fail_layer": "input_consumption",
    "missing_evidence": "consumption of admitted frozen input not proven",
    "next_round_fix": "execute must read admitted inputs and produce consumption receipt with sha256",
    "progress_note": "相比上轮：本轮新增 frozen_control_set.json（知识积累，即使未通过也记录）"
  }
}
```
- 顺带解决 `information_gain=0` 失真：verify 输出 `progress_since_last_round`（完成度增量），供 next_decide 判 gain

### 3.3 新增事件 `cycle.round_handoff`（内容级交接单）

**作用**：在每轮 learning_effect 后生成"研究员交接单"，把**内容级**传承（而非摘要级）传给下一轮。

**输出**：
```json
{
  "round_handoff": {
    "inherited_facts": ["上一轮验证为真的事实/有效方法"],
    "rejected_reasons": ["verify 拒绝的具体层+缺什么证据"],
    "effective_methods": ["上一轮有效的执行方法"],
    "next_actions": ["下一轮具体任务，含输入与验收"],
    "artifacts_index": ["上一轮产物路径清单"],
    "avoid_repeat": ["不得重复的动作（签名级）"]
  }
}
```

### 3.4 改 `cycle.iteration_next_decide`（cycle.py L762-791）

**现状**：只取 verify/reflect/design 的 semantic_output 顶层。

**改动**：
- 输入升级：读上一轮完整产物（action 的 artifacts_index、verify 的 verdict_report、reflect 的 lesson 全文）
- prompt 增加："必须基于 round_handoff 的 rejected_reasons 判断下一动作是否重复"
- information_gain 采用 verify 的 progress_since_last_round（不再固定 0）

### 3.5 改 `cycle.round_design`（cycle.py L441-484）

**现状**：previous 只取 budget_guard 语义。

**改动**：
- previous 输入改为 round_handoff 全文（inherited_facts/rejected_reasons/effective_methods/next_actions）
- prompt 强制："next_round_goal 必须显式解决上一轮 verdict_report 的 missing_evidence"

### 3.6 flow 升级：`ROUND` 3.5.0 → 3.6.0（events/event_flows/cycle.py L81-89）

```
... core_settlement → learning_effect → round_handoff(新) → next_decide → problem_update → budget_guard
```

---

## 4. 改动清单汇总

| 类别 | 文件 | 事件/节点 | 改动 |
|---|---|---|---|
| 改 | events/active_learning.py | source_retrieve | 真实 HTTP 抓取（arxiv/pdf/GitHub/文档）+ failures 清单 + source_kind + 禁止静默回退 |
| 改 | events/active_learning.py | source_read | 深度阅读→borrowable_cards（core_idea/key_method/model_usage/transfer_points），上限 8-10 |
| 新增 | events/active_learning.py | transfer_mapping | 借鉴卡片→可执行项目动作映射（target_component/action/expected_effect） |
| 改 | event_flows/builtins.py | ACTIVE_LEARNING | 2.1.0→2.2.0，read 后插入 transfer_mapping 节点 |
| 改 | events/autonomous_evolution.py | tests | 最小独立验证用例 + baseline_expected + 隔离子进程 |
| 改 | events/autonomous_evolution.py | tests_preflight/tests_review | infra_error 分类→repair_hints→进入 test_repair 循环而非终局 |
| 改 | events/autonomous_evolution.py | freeze | 降级冻结分两级：degraded=diagnostic（仅诊断，不 apply）；degraded=minimal_case（纯 additive patch + tests 节点最小用例 + baseline_expected 断言仍成立才可 apply） |
| 改 | events/autonomous_evolution.py | skip | freeze 不 ready 但有 degraded 实验时允许继续 |
| 改 | events/autonomous_evolution.py | apply_source_handler | 接受 minimal_case 证据；diagnostic 直接 no_attempt；dry_run→applied 两阶段；production_effective 标注 degraded_evidence |
| 改 | events/autonomous_evolution.py | attempt_controller | 回环区分 behavioral（允许）vs infra（不回环→failure_analyze 记 infra_blocker→needs_human_intervention）；consecutive_infra_errors≥2 直接 terminal stop |
| 改 | events/project.py | action_execute | goal_coverage + artifact_claims |
| 改 | events/project.py | outcome_verify | verdict_report（fail_layer/missing_evidence/next_round_fix/progress_note） |
| 改（hermes调整） | events/cycle.py | iteration_next_decide | 输出 schema 增加 round_handoff 字段（内容级交接单），round_design previous 改读 next_decide 完整输出；不再新增独立事件 |
| 改 | events/cycle.py | iteration_next_decide | 输入升级为交接单+产物清单+verdict_report；information_gain 用 progress |
| 改 | events/cycle.py | round_design | previous 输入改为 round_handoff 全文 |
| 改 | event_flows/cycle.py | ROUND | 3.5.0→3.6.0，learning_effect 后加 round_handoff 节点 |

## 5. 验证计划（改完后怎么确认）

1. **主动学习**：提交 wm_eval_probe 类任务，检查 source_retrieve 的 sources 含真实 https（arxiv pdf / GitHub raw）+ failures 清单；source_read 输出含 borrowable_cards 的 core_idea/transfer_points；synthesize/transfer_mapping 引用具体组件
2. **自进化**：构造一个可复现 issue 的 job，检查 tests_preflight 不再 infra error、freeze degraded 路径跑通 isolate→baseline→candidate_run→compare（minimal_case_evidence）、apply 走 dry_run
3. **迭代**：检查 round_handoff.json 落盘且下一轮 design 的 next_round_goal 引用上一轮 missing_evidence；verify 输出 verdict_report；连续两轮 progress_since_last_round 非 0（知识积累被识别）
4. 回归：30 分钟全链路 job 五项（迭代/主动学习/自进化/消息/PDF）不退化

## 6. 依赖与注意

- 真实抓取需要网络出口与反爬容忍（arxiv 200 已验证可达；GitHub raw 需防 404 幻觉——抓取失败必须显式记录）
- 改代码后**必须重启实例 + shared_worker** 加载新 event catalog（历史 3 次踩坑）
- 新增事件需注册 EventDefinition + flow 版本升级；pinned job 用旧版本 flow 不受影响（版本化机制已有）


---

## 7. hermes 复核结论（2026-10-06，两边一致）

### 三点调整（已采纳）

1. **freeze 降级分两级（安全门控）**
   - `degraded=diagnostic`：只跑 isolate→baseline→candidate_run 作诊断，**不进 apply 路径**，证据标注 diagnostic_only，不能 promote
   - `degraded=minimal_case`：仅当 candidate patch **纯 additive**（不修改现有函数签名）且最小用例来自 **tests 节点**（非 candidate 自带）才允许；compare 必须含至少一个 baseline_expected 断言且该断言在 candidate 上仍成立（防 candidate 偷改基线行为）
   - `apply_source_handler` 对 diagnostic 直接 no_attempt；minimal_case 走 dry_run→applied；production_effective 标注 degraded_evidence 可审计

2. **不新增 round_handoff 事件，扩展 iteration_next_decide 输出**
   - next_decide 输出 schema 增加 round_handoff 字段（inherited_facts/rejected_reasons/effective_methods/next_actions/artifacts_index/avoid_repeat）
   - round_design 的 previous 输入从 budget_guard 改为 next_decide 完整输出
   - 省一次 LLM 调用，handoff 由已看全轮证据的 next_decide 一次性生成，一致性更好

3. **attempt_controller 回环区分失败类别**
   - behavioral（断言/逻辑错误）→ 允许回环重生成
   - infra（import/环境问题）→ 不回环，failure_analyze 记录 infra_blocker，issue 标记 needs_human_intervention
   - consecutive_infra_errors ≥ 2 → terminal stop，防死循环烧预算

### 实施顺序（hermes 建议，我方同意）

1. **主动学习**（source_retrieve 真实抓取 + source_read 深度阅读 + transfer_mapping）
2. **迭代**（next_decide 扩展 + verdict_report + action_execute 产物绑定）——依赖主动学习提供真实来源
3. **自进化**（tests 质量 + freeze 两级降级 + apply 两阶段 + 回环控制）——依赖前两个的输出质量

### flow 版本化确认（hermes 源码验证）

- EventFlowRegistry 按 (name, version) 索引，历史版本保留在 HISTORICAL；pinned job 的 flow 文件存 definition_version，运行时从文件恢复，不查 registry 当前版本
- 升级时保留历史别名：`ACTIVE_LEARNING_V2_1 = ACTIVE_LEARNING`（2.1.0 钉死为历史）、`ROUND_V3_5 = ROUND`，再建 2.2.0 / 3.6.0
