---
id: rsi_interface_web_bubble
title: Web 工作气泡投影与展示顺序
tier: L2
authority: canonical
updated_at: 2026-12-17
owner: partner
tags: [rsi, web, bubble, projection, ui]
schema_ref: ""
max_chars: 9000
---

# Web 工作气泡投影与展示顺序

## 文本来源优先级

一个已完成 Job 的气泡正文按以下顺序取：

1. Job `metadata.turn_reply`（direct answer）；
2. 真实 `delivery.send_text` 事件（先 session log，缺失时回退 legacy run log）；
3. 人类可读 summary markdown（`report_markdown` 优先，拒绝 `{...}`/`<tool_exec>` 机器产物）；
4. 最后才用 artifact/run log fallback。

2026-12-11 修复：session log 只有 lifecycle 事件时，旧实现会跳过 legacy delivery 事件，
落到含 JSON 的 artifact summary，导致气泡显示 sources/claims JSON。现在 `delivery_text`
会回退 legacy run log；artifact summary 优先 markdown 并拒绝机器 JSON/tool trace。

## 展示顺序（2026-12-17 统一收束 + 二级收束）

- 所有助手气泡同一套格式：**气泡头（状态/流程标签/标题/耗时/事件数/模型/caret）→ 审批卡不在气泡内（迁至输入框上方 ApprovalDock）→
  过程收束区 → 回复正文 → 非 CUA 图片（附件/产物）→ 交付产物 → 错误/重试**。
- **一级收束（气泡）**：`work-head` 控制过程收束区。已结束（done/error/cancelled）默认收束；运行中默认展开；
  用户手动点击后，本实例内状态变化不再覆盖（`manualTraceRef`）；未手动操作时 `running → done` 自动收束。
  收束时只显示气泡头 + 正文 + 非 CUA 图片 + 产物 + 错误/重试。
- 过程收束区内容与顺序：**CUA 操作记录（`操作记录 · N 条动作`）→ 过程轨迹（`过程轨迹 · M 步`）→ 审计事件**
  （`details`，默认收束，位于底部）。`computer_use` 与 `iteration`/`guard` 共用该结构；`direct` 不显示收束头/过程区。
- **二级收束（每一步，默认收束）**：
  - 普通迭代/研究 step：`flow-step-head`（状态点、label、状态、时间、一行摘要、caret）→ 展开「具体执行」：`detail` 全文
    （pre-wrap、可滚动、不截断）、错误、`event_id`、类型/状态/时间；`step.cua` 时展示该动作详情/截图。
  - CUA 动作：`cua-action-head`（状态、`应用 · 动作`、耗时、一行结果摘要、caret）→ 展开「具体执行」：可读键值参数
    （`params_summary`，空则「（无参数）」）、`result` 全文、`error`、审批决策/理由/操作人、截图缩略图（点击 `onOpenImage` →
    ImageViewer）、动作 ID/耗时。待审批动作不在动作行里重复允许/拒绝按钮。
  - 展开状态按 `step.event_id || step-<index>` 与 `action.action_id` 记录在 `Set` 中；2s 轮询保持已展开项，新增项默认收束；
    气泡收起再展开也保留二级展开状态。
- **待审批迁出（2026-12-17）**：pending 审批卡不渲染在气泡内；统一由 `ApprovalDock`（紧贴 `.chat-composer` 上方）承载：
  CUA 卡含「需要你审批」、`电脑操作 · 应用 · 动作`、参数、倒计时、允许/拒绝（reason 固定「网页手动批准」/「网页手动拒绝」）；
  通用工具审批同迁入；running+pending 提示与动作详情的批准/拒绝历史保留。
- **截图归属**：CUA 截图（`source === "cua"`）不再进入 body 的 `bubble-image-grid`；仅展开对应动作后显示缩略图并可点开查看。
  附件/产物图片仍在 body 网格。
- 选择器保留：`data-flow`、`data-bubble-id`、`data-status`、`bubble-partner`、`work-card`、`work-head`、`work-trace`、
  `flow-step`、`cua-trace`、`cua-action-row`、`bubble-image-grid`。
- 测试映射：`src/test/WorkBubble.test.tsx`（一级/二级收束、运行/完成、待审批不渲染在气泡、轮询保持、截图归属、CUA 步骤、自定义参数）、
  `unifiedBubble.test.tsx`（MessageRow 无气泡审批/图片/产物）、`ApprovalDock.test.tsx`（审批坞 CUA/通用卡、固定理由）、
  `ChatApproval.test.tsx`（手动/自动、localStorage、payload、审批坞位置）、`CuaActivity.test.tsx`（动作二级收束/审计）、
  `bubbleMedia.test.tsx`（applyLiveCua/ImageViewer）。

## 历史损坏气泡的显示修复

对于旧版本已经落盘、正文是机器 JSON 的 finalized work bubble，`get_conversation` 在
**读取投影**时用当前可靠 delivery 文本修复显示，并在 `extra.projection_repaired=true`
标记；存储仍保持 append-only，不重写历史文件。

## 限制

- 只修复 finalized work bubble 的机器 JSON 文本；
- 真正的旧 Job 若没有可靠 delivery 文本，仍会落到 artifact summary。

## 过程区 v4（2026-12-17）：计划 + Flow 框 + 事件

用户要求：气泡里每一条对应一个 event（直接回复/迭代/电脑操作统一）；每条给出 event 名 + 二级「具体执行」；有 Event Flow 时每个 flow 一个框（flow 名 + 执行时间）；最初 plan 与中间「下一轮」选择也要写出来；direct_answer / computer_use 也作为 flow；去掉气泡头部「工作/直接回复/电脑操作」的类型区分。

### 投影字段（`partner/web/bubble_view.py` + `partner/web/bubble_flows.py`，additive）

`BubbleView` 保持 `schema_version=1` 与原字段（`flow_type`/`steps`/`cua`/`progress`/`artifacts`/`images`/`attachments`…不变），新增：

- `trace_version: 1`
- `plan: PlanBlock[]`：`{at, kind:"entry"|"round"|"route", title, text, steps[], flows[], route, reason, goal}`。
  - `entry`：本轮计划（在第一个 flow 前），`flows` 为 `flow_plan`/round_plan 的真实 flow 名；`steps` 来自 `supervise.round_plan` 的 `acceptance`、`project.plan_propose.selected.parameters.plan_steps` 或 precomputed_plan；`goal` 来自 intent_contract/round_plan；取不到就不编（steps 可为空）。`text` 为「本轮计划：调用 flow X（；目标：<goal>）」，步骤由 UI 列表呈现、不写进 text；direct_answer/computer_use/quick_action 的 goal 即用户原话且无显式步骤时，text 只写「本轮计划：调用 flow X」，不再单独显示目标行。
  - `round`：多 flow 时后续 flow 的本轮计划（来自该 flow 的 `supervise.round_plan`），放在前一个 flow 与下一个 flow 之间。
  - `route`：`core.route_next`（`semantic_output.primary_route/reason/next_event_candidates`）与/或 flow `selected_route`；标题统一「下一步决策」，`text` 只写决定行（`决定：继续（continue）` / `决定：完成（complete）` / `决定：<route>`），`route`/`reason`/`next_goals`/`flows` 结构化呈现，不再在 text 里堆叠 `route=...`/原因。`continue` 时 `flows` 为下一 flow 或当前 flow，`steps`/`next_goals` 为真实 next goal；`complete/waiting` 时 `flows` 为空（除非确有下一 flow）。单 flow 时放在该 flow 框之后；多 flow 时放在前一个 flow 与下一个 flow 之间。PlanBlock 额外带 additive `next_goals`。
- `flows: FlowBox[]`（仅用户可见 flow；`lifecycle_notification`/`notify_job_*` 不污染气泡，放入 `internal_flows` 供调试）：
  `{flow_id, name, flow_type, version, label, status, started_at, finished_at, duration_ms, planned, event_count, events: EventRow[]}`。
  - 数据来自 `state/run_logs/<job>/events.jsonl` 的 started/finished 合并 + `state/event_flows/<flow_id>.json`（`node_summaries`/`selected_route`/`definition_version`/`node_outputs`）+ `flow_plan`；多 flow 历史 job 按开始时间排序。
  - `label` 中文说明（`direct_answer`=直接回复、`computer_use`=电脑操作、`project_iteration`=项目迭代…，未知回落 flow_type）。
- `EventRow`：`{event_id, event_type, node_id, label, status, started_at, finished_at, duration_ms, attempt, summary, error, detail}`。
  - `label` 中文可读名（`computer_use.prepare`=准备电脑操作、`computer_use.plan`=规划电脑操作、`computer_use.run`=执行电脑操作、`computer_use.verify`=验证电脑操作结果、`computer_use.compose`=撰写结果、`delivery.send_text`=发送、`delivery.verify`=送达确认、`interaction.entry_reply`=生成回复、`supervise.round_plan`=本轮计划、`core.route_next`=下一步决策、`project.plan_propose`=项目规划…，未知回落 `event_type`）。
  - `summary`：优先 flow `node_summaries.headline`，其次 `output.summary`/route/plan/answer 等；`error` 来自 output/run_log。
  - `detail`：`headline/outcome/summary/claims/text/answer/plan/steps/goal/route/reason/next_goals/actions/artifacts/evidence_refs/metrics/output_excerpt` 等按事件类型填充；`computer_use.run` 的 `detail.actions` 是该事件的 CUA 动作（沿用 `_normalise_cua` 字段：状态/应用/动作/耗时/params_summary/result/error/decision/reason/screenshot_url 等），**不再另立操作记录/动作区块**。
- `trace: [{type:"plan", plan}|{type:"flow", flow}]`：按时间/逻辑排好的渲染序列：entry plan → flow 框（多 flow 依次，中间插 round/route plan）→ 末尾 route plan。
- `internal_flows: FlowBox[]`：`lifecycle_notification` 等内部 flow（页面不渲染）。
- **旧记录回退**：无 run_log 时从既有 `steps`/`cua` 合成单个 legacy flow（`flow_id=legacy`，`name` 取推断 flow_type，`label=历史记录`；`events` 由 steps 映射，`event_type=legacy.step`；仅 cua 时合成 `computer_use` flow + `computer_use.run` 事件承载 actions）；无 steps/cua 或仅 lifecycle 的终态气泡 `flows=[]`、`trace=[]`，正文/产物正常显示；legacy `steps`/`cua` 始终保留。排队中仅有 flow_plan 的任务渲染 entry plan + 0 事件 planned flow 框；旧多 flow 历史任务（如 `self_improvement_cycle` + `autonomous_evolution*`）按真实事件流渲染多个 flow 框。

### 前端渲染（`WorkBubble.tsx` + `FlowTrace` 辅助 + `CuaActivity` 复用）

- **头部统一**：去掉 `flow-label`（对话/工作/电脑操作/安全边界）与类型标题；保留 `work-head` 折叠按钮、状态图标/文案、模型、耗时、`N 个 flow · M 个事件`、caret；`data-flow`/`data-bubble-id`/`data-status`/`.work-card`/`.bubble-partner` 保留。`direct` 气泡同样使用统一头部 + flow 框。
- **一级收束**：结束默认收束、运行中展开、手动切换优先；`work-trace` 内依次渲染 `trace`：`.flow-plan` 计划块（标签「计划」/route 用「下一步」+ flow chips + 时间；entry/round 显示 text（不重复目标）+ steps；route 显示「决定：继续（continue）/完成（complete）」+「下一轮目标：…」+「下一步：继续 flow X」+「原因：…（原文：…）」）与 `.flow-box`（`data-flow-name`/`data-flow-id`）。常见 reason 本地化：「没有满足触发条件的确定性下一步」「大目标看似完成但仍有关键缺口，继续下一步」「已结算证据支持再执行一轮有界的项目迭代」，英文原文放在 `.flow-plan-reason-raw` 次要位置；其余 reason 原样显示并加「原因：」分隔。
- **Flow 框**：`.flow-box-head`（`aria-expanded`，默认展开，可整框收束）显示 flow 名（真实名如 `computer_use`/`direct_answer`/`project_iteration`）、中文说明、版本、状态、起止时间/耗时、事件数、caret；框内事件行按顺序。
- **长事件列表**：flow 框内事件列表 `.flow-event-list` 保持 `max-height:420px; overflow-y:auto` 滚动；事件行 `.flow-event-row` 为 `flex: 0 0 auto; min-height:32px`（不可被 flex 压缩，29 事件时每行 ~36px），嵌套 `.cua-trace-actions > .cua-action-row` 同样不收缩；`trace.test.tsx` 有 CSS 回归断言。
- **事件行**：`.flow-event-head`（`aria-expanded`，默认收束）：状态、中文名、原始 `event_type`（mono，可复制）、时间/耗时、`·` 分隔、一行摘要、caret；展开 `.flow-event-detail`「具体执行」：summary/headline/outcome、plan/steps/goal、text/answer、route/reason/next_goals、`computer_use.run` 的 CUA 动作列表（`.cua-action-head`/`.cua-action-detail`：参数、结果、错误、审批 decision+reason、截图缩略图→`onOpenImage`）、错误、output_excerpt、`event_id/node_id/event_type/attempt/started_at/finished_at/duration_ms`（复制按钮）。
- **CUA 审批/截图**：`CuaApprovals` 仍在收束区外始终可见（`data-testid="cua-approvals"`）；`computer_use.run` 详情里的截图缩略图点开走既有 ImageViewer；body 图片网格不放 CUA 截图（附件/产物仍在）。
- **展开状态**：`expandedFlows`（默认展开，记录手动收起的 flow）、`expandedEvents`（按 event_id，默认收束）、`expandedActions`（按 action_id）在 `WorkBubble` state 中，轮询/收起再展开保持；新 flow/事件默认（flow 展开、事件收束）。
- **审计/技术**：`cua.events` 仍以折叠 `details.cua-events` 放在过程区末尾。
- **兼容**：前端以 `bubble.trace` 为准（后端对所有旧记录也会给出 trace），否则 `bubble.flows`+`bubble.plan`；两者都缺时按 `steps`/`cua` 回退合成 legacy flow；旧 fixture/旧会话正常显示。`flow.status` 归一为 `completed/failed/cancelled/suspended/...`（旧 bubble 回退用 `done/running/error/cancelled`）。
- **测试映射**：`tests/test_bubble_flows.py`（投影：direct 3 事件/computer_use 7 事件+run 动作/迭代 round_plan+route/多 flow/lifecycle 抑制/legacy 回退/真实工作区只读）；`src/test/WorkBubble.test.tsx`（flow 框/事件行/二级详情/CUA 动作/截图/计划块/下一轮/头部无类型标签/折叠与轮询/审批/legacy）、`unifiedBubble.test.tsx`、`CuaActivity.test.tsx`、`bubbleMedia.test.tsx`。
- 证据：`docs-local/evidence/20261217-bubble-flows/`。
