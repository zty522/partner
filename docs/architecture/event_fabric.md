# Partner Event Fabric：事件化运行与多前端投影

updated_at: 2026-09-10  
authority: canonical

## 宪法

Partner 的事实原语是 Event，不是 QQ 消息、GUI 卡片、定时周期或某个实例的日志。完整链路是：

`输入 Event → 意图 Event → 选择 Event → 可并行的领域 Event → 结构化 Summary → 下一 Event 候选`

每个终态 Event 必须生成 `EventSummary`。Summary 至少包含终态、标题和结论，可进一步携带 Claim、Evidence 引用、Artifact、指标、失败责任/机制、三类增量、生产是否生效、下一 Event 候选和通知语义。缺少 Summary 的 Event 不能合法完成。

## 六个系列

| series | 负责什么 | 不负责什么 |
|---|---|---|
| `interaction` | 接收消息、理解意图、授权边界、项目路由 | 执行业务工具 |
| `project` | 承接 Receipt、实施领域动作、形成业务增量 | 把学习或代码修改冒充项目推进 |
| `active_learning` | 面向外部知识发现缺口、检索、验真、采用 | 修改 Partner 生产代码 |
| `self_evolution` | 面向 Partner 自身 Issue、Candidate、隔离验证与晋升决策 | 自批生产或把报告当改进 |
| `selector` | 根据已有 Summary 选择一组互不冲突的下一 Event | 直接调用工具或修改证据 |
| `frontend` | 把同一事实投影到 GUI、TUI、QQ | 成为第二套运行时 |

## 并发语义

Selector 不再全局只选一个“下一步”。它可同时选择多个已满足 prerequisite、且 `concurrency_key` 不冲突的 Event。例如 02 项目实验与 04 外部学习可以同时进入 ready；同一项目的两个写动作保持串行。最终是否获得进程槽仍服从资源自适应仲裁。

这不是自由并发：每个 Event 都有 root/parent/correlation、prerequisite、project/job/instance 和 concurrency key。需要人工授权的 Candidate 会被延迟，不因“尽量少人工”而跳过危险或不可逆边界；普通的只读、隔离验证和可回滚动作无需真人在线确认。

## 本地真值与三端展示

权威日志位于 `partner_workspace/state/event_fabric/`：

- `events.jsonl`：创建和状态迁移；
- `summaries.jsonl`：每个终态 Event 的结构化总结；
- `selections.jsonl`：候选、选择、推迟原因；
- 三者逐文件使用 append-only 哈希链。

GUI 展示项目时间线与 Event Inspector；TUI 用 `/events` 和 `/event <id>` 查询。QQ 是稀疏通知通道，不承载完整 Event 流。后台原生循环不再逐轮广播“收到/开始/步骤/结果/PDF/完成”；项目里程碑、阻塞、审批、晋升/回滚或用户查询才允许投影为推送。用户直接发起的有界手动任务仍保留真实步骤回执。

## 与既有 Event/Harness 的关系

本节原文记录了 Sprint 30 当时的过渡边界：Event Fabric 只是协调/观察平面，
工具仍由旧 Harness 执行。该长期方向已被 ADR 0097 替代。最终架构中 Event Fabric、
Event Flow 和薄 Event Runtime 共同组成唯一执行体系；旧 MindEvent/Harness Registry/
PlanExecutor 不再保留为兼容 executor。Receipt 和 Evidence 继续作为终态真值产物。
