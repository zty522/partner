---
id: adr_0118_public
title: 0118 — 统一 entry/flow/气泡框架（记录层与展示层分离）
tier: L2
authority: canonical
updated_at: 2026-12-15
owner: partner
tags: [adr, architecture, web, cua, bubbles]
schema_ref: ""
max_chars: 40000
---

# 0118 — 统一 entry/flow/气泡框架

> 状态：decision（2026-12-15，用户拍板方向）
> 范围：`/api/turn` 唯一入口、direct_answer/computer_use 真实 flow、记录层/展示层分离、旧对话重投影、CUA 跨进程审批；不新增第二入口。

## 背景

此前一个用户消息有三条形态：

1. 普通消息 → `start_work` → Job → 预建 `project_iteration` 或 `quick_action` flow；
2. 显式电脑操作 → `_cua_turn` 在 web 线程直接跑 AgentLoop，**无 Job/flow**；
3. 自进化守卫 → web 直接 `finish_message` 安全提示，**无 Job/flow**。

气泡按 `extra.kind = chat|work` 分支、CUA 走独立面板；直接回复由 `entry_decision` 直接完成 Job 并关闭预建 flow，`direct_answer` flow 实际不执行。历史消息还有无 `extra` 的 legacy、evolution、CUA 等形状。

## 决策

1. **一个入口 → 一个 Job → 一个 flow 集合 → 一套气泡**：`/api/turn` 所有消息都 `start_work`；CUA 与 guard 由确定性规则预注册 `entry_flow`（`computer_use` / `direct_answer` + guard reply），仍走同一 Job/flow/run_log/气泡。
2. **direct_answer 与 computer_use 是真实 flow**：
   - `direct_answer__1.4.0`：`interaction.entry_reply → delivery.send_text → delivery.verify`，复用 entry decision 的唯一 reply；flow 内 **0 次额外模型调用**（普通 direct 总模型调用 ≤1；guard 0 次）。
   - `computer_use__1.0.0`：`prepare → plan → computer_use.run → verify → compose → send → delivery_verify`；AgentLoop + ToolPipeline + `computer_use` 工具在 flow 内执行；`cua:<assistant message_id>` 绑定由 flow 传递，模型 session_id 不覆盖；CUA 关闭也走 flow 给确定性结果。
3. **记录层是事实源，展示层是纯投影**：`partner/web/bubble_view.py::project_bubble(record, job, flow_state, workspace)` 输出统一 `BubbleView`（flow_type direct/iteration/computer_use/guard、steps、artifacts、attachments、images、cua、status、final_text…）；`/api/chat` 的 `messages[].bubble` 由投影生成，旧字段保留兼容；前端只消费 `BubbleView`，`WorkBubble` 是唯一 assistant 气泡，chat/work 分支与独立 CUA 面板移除。
4. **历史不改写、读时重投影**：旧消息按 `job.flow_type`/`extra.kind`/`extra.cua`/`extra.steps` 兼容映射；缺 job 优雅降级；可选迁移脚本仅备份/dry-run/幂等/回滚，默认读时投影。实测全量历史会话 162 文件/347 消息均有 bubble、投影失败 0。
5. **CUA 跨进程状态**：`computer_use` flow 在 executor 进程执行、审批/桥在 web/桥进程；`CuaService` 在读写/等待前从 `state.json` 重载，poll/result 持久化前重载，避免 stale overwrite；审批仍 fail-closed、逐动作审计/账本、默认关闭/allowed_apps 不降级。
6. **用户定义权**：交互协议规则放 `rules/`（proposed → 用户批准后 approved + protocol_version）；rules/、review 管线进 protected；agent 只提议、不批准、不改标签/holdout。

## 后果

- 删除 `_cua_turn` 旁路线程与 turn.py 内 guard/direct `finish_message`；所有消息可在 run_log 看到 flow 节点。
- 旧 `direct_answer__1.3.0` 保留供旧 job pin；新消息走 1.4.0。
- CUA 动作/截图在 executor/web 多进程间通过磁盘状态同步；同 uid 多进程并发写仍是已知限制（读-改-写窗口）。
- 公开审计/协议进化的“规则→行为”接线以此为基础：entry prompt 注入 approved rules；protocol_version 写入 contract/message/气泡。

## 证据

`docs-local/evidence/20261215-unified-flow-bubble/`（inventory、U1–U9、e2e、history_projection_report、REPORT/ACCEPTANCE）；`docs-local/evidence/20261215-protocol-evolve/`。

## 追加（2026-12-17）：统一一级收束 + 每步二级收束

- 用户要求：电脑操作气泡与普通执行一样可收束；每条具体执行（CUA 动作 / iteration step）二级可收束、默认收束。
- 决定：`WorkBubble` 的 `.work-trace` 为唯一过程区（CUA 操作记录 → 过程轨迹 → 审计事件）；已结束默认收束、运行中展开、
  手动切换优先；`CuaApprovalCard` 始终在收束区外；CUA 动作与 flow step 各自为 `aria-expanded` 按钮 + 「具体执行」详情；
  CUA 截图从 body 网格移入动作详情；轮询按 `event_id`/`action_id` 保持展开状态。
- 代价：详情按需渲染（默认不进入 DOM）；CUA 截图需展开动作才能看到（待审批卡不受影响）；`work-head` 收束状态为组件本地状态
  （切换会话后按默认重新初始化）。

## 追加（2026-12-17 晚）：过程区改为「计划 + Flow 框 + 事件」

- 用户要求气泡内每条对应一个 event、每个 Event Flow 一个框、初始 plan 与中间下一轮选择要显示、直接回复/电脑操作也是 flow、头部不再区分工作/直接回复/电脑操作。
- 决定：`BubbleView` additive 新增 `trace_version=1`、`plan`、`flows`、`trace`、`internal_flows`（保留 `schema_version=1` 与全部旧字段）；由 run_log（started/finished）+ flow 文件（node_summaries/selected_route）+ flow_plan/intent_contract + round_plan/route_next 投影；`lifecycle_notification` 默认不渲染；`computer_use.run` 的 detail 承载 CUA 动作/审批/截图；旧 steps/cua 合成 legacy flow 回退。
- 前端 `WorkBubble` 以 `trace` 顺序渲染计划块 + flow 框（名/耗时/状态/事件数，可整框收束）+ 事件行（中文名+event_type+二级具体执行），头部统一去类型标签；审批卡仍收束区外；展开状态按 flow_id/event_id/action_id 轮询保持。
- 2026-12-17 复核修复：长事件列表（29 事件）在 420px 滚动容器内曾被 flex 压缩成 ~10px 灰条；修复为事件行 `flex:0 0 auto; min-height:32px`（CUA 动作行同样保护），实测每行 36px、列表可滚动；`trace.test.tsx` 增加 CSS 回归断言。
- 取舍：单 flow 迭代的「下一轮」选择（`core.route_next`）显示在该 flow 框之后（真实任务通常只执行一个 flow；多 flow 任务则插在 flow 之间）；初始 entry plan 对 direct/cua 无真实 plan 步骤时只列 flow 名（goal 即用户原话，不重复显示），iteration 保留真实 goal/步骤且目标只显示一次，不编造步骤；route 块统一「下一步决策」+ 决定行 + 下一轮目标/下一步/原因（常见英文 reason 本地化、原文放次要位置），事件行时间与摘要加 `·` 分隔；`lifecycle_notification` 仅进 `internal_flows` 调试不展示；仅 lifecycle 的终态气泡 trace 为空（正常显示正文），仅 `steps`/`cua` 的旧记录合成 legacy flow 回退；真实数据验证：direct_answer 3 事件、computer_use 7 事件（`computer_use.run` 携带 CUA 动作/截图）、project_iteration 29 事件 + route 块，旧多 flow 任务（self_improvement_cycle/autonomous_evolution）亦正常分框。


## 2026-12-17 追加：CUA 审批坞与手动/自动审批模式

- **审批坞（ApprovalDock）**：pending 审批卡从气泡内迁出，统一渲染在对话 thread 与 `.chat-composer` 之间（紧贴输入框上方），
  包含「需要你审批」标题、CUA 卡（`电脑操作 · 应用中文 · 动作中文`、参数、倒计时、允许/拒绝）与通用工具审批卡；
  无 pending 不渲染。气泡内仅保留 running+pending 的「等待审批后继续操作电脑。」提示，批准/拒绝历史仍在动作详情。
  理由：用户反馈气泡内审批卡「一闪而过」、位置远离输入区；审批属于输入区交互，不应随气泡收束/轮询移动。
- **审批模式**：`/api/turn` 新增 `cua_approval_mode: manual|auto`（默认 manual），经 contract → entry → run_cua_turn →
  run_agent_turn → CuaApprovalProvider；auto 在创建动作后立即 `approve(decided_by="auto", reason="自动审批模式")`，
  audit 仍记录（approved/denied 事件新增 `decided_by`/`reason`）；前端 composer-bar 提供「手动审批/自动审批」分段控件
  （localStorage `partner.cuaApprovalMode`）。手动审批不再被本机 supervisor 自动批准；用户明确选择自动审批时才自动放行。
- **Excel 截图链路**：`open` 动作加入 `DEFAULT_ALLOWED_ACTIONS`，`app:"excel"` + `params.path` 打开工作簿，随后 `screenshot`；
  截图脱敏保存改为 PNG `compress_level=3`（去掉 `optimize=True` 的 0.5s+ 编码开销）；本机 bridge 增加独立心跳线程 +
  JPEG q85 上传 + excel/open 支持，心跳超时调至 15s，避免大截图上传期间假性 `bridge_disconnected`。


## 2026-12-17 追加：CUA 截图进正文+附件、审批不自动关闭/不闪弹、工具栏靠左

- **截图双呈现**：CUA 截图同时作为气泡正文图片（`images[].source="cua"`）和附件（`attachments[].source="cua"`，`/api/cua/actions/<id>/screenshot`，可下载/点开）；回复文本里的服务器 artifact 路径在投影时替换为「截图（见下方图片/附件）」；旧会话重投影即时生效，不改写历史记录。
- **manual 不自动确认/不自动关闭**：`request_action(no_approval_expiry=True)` 以 `expires_at=0` 为哨兵；wait/approve 永不超时；审批坞显示「等待你处理」；本机 supervisor 不再自动批准（`auto_approve=false`）。
- **auto 不闪弹**：`request_action(auto_approve=True)` 在同一锁写里直接落 `approved` 并记 `requested`+`approved` 审计（`decided_by=auto, reason=自动审批模式`），动作从不以 pending 出现；服务端原两次写改为一次。
- **工具栏**：composer-bar 顺序改为 附件 → 手动审批/自动审批（左）→ 模型/发送（右）。
