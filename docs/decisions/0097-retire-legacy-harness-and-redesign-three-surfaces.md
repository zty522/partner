# ADR 0097：退役旧 Harness，三端按同一 Event 产品合同重建

状态：Accepted for implementation；尚未执行代码迁移  
日期：2026-09-11

## 背景

Sprint 35 已建立 canonical Event Catalog、Event Flow 和单节点 Runner，但当前生产仍存在
`Application → inbox → mind/executor → batch_plan → run_harness_plan → default_registry`
的兼容路径。`project.action_execute` 也仍回调旧 registry。这使 Event 粒度、恢复、
消息和报告既受新 Flow 约束，又受旧 Harness 逻辑影响。

GUI 同时保留 tkinter、大型旧 Qt、`modern` 和 `studio` 多套实现；TUI 仍主要由命令和
多状态文件组装；QQ bridge 同时承担 transport、会话、路由和消息拼装。三端虽已部分
共用 Application Service，但仍未共享一份完整的用户投影合同。

## 决策

1. 旧 Harness 是待退役实现，不是长期兼容层。
2. 保留的只是一个薄 Event Runtime；它承担调度、超时、权限、恢复、真值和观测，
   不承担 LLM 规划、项目决策、学习选题和用户文案。
3. 新 Application Job 只能由 EventFlowRunner 执行 pinned Flow，禁止再投递旧 batch plan。
4. GUI 和 TUI 重新实现，新版验收前旧代码仅用于保留当前可用入口；验收后删除，
   不保留多主界面。
5. QQ 收敛为 Channel Adapter，不自行路由或编写业务结论。
6. GUI、TUI、QQ 共用 `ApplicationCommand / JobView / UserUpdate / ArtifactView / EventDetail`；
   任何表面不得成为第二套运行时。
7. PDF 保留领域化生成和真实图证门，但它只是产物，不是消息不清楚的替代品。

## 原因

继续保留新旧两套执行逻辑，会使每次新 Event 都要兼容旧步骤、旧恢复和旧消息。
一次性立下退役目标，才能让“Event-first”从记账原则变成真正的生产执行事实。
三端先共用产品合同再独立实现，可以防止再次只更换界面外观、但仍向用户展示
不同的状态和语义。

## 后果

- 迁移期内不向旧 Harness 添加新功能；只允许保持现有生产安全的缺陷修复。
- 迁移结束要以“零生产引用 + 真实端到端证据”验收，不能只把旧类改名。
- GUI/TUI 的旧源码现在不删；只有在新版主观和客观验收后才执行删除。
- 三端的用户可见文案由 Event 结果驱动的写作/批评链生成，不由 transport 内硬编码模板。

## 对应 Sprint

完整范围、实施顺序、消息示例和验收门见
`docs/sprints/sprint_36_纯Event生产迁移与三端重构.md`。

