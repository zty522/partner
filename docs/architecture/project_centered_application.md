# 以项目为中心的统一应用层

updated_at: 2026-09-10  
authority: canonical

## 为什么重构

旧形态把“实例身份、项目角色、聊天入口、Worker 进程、QQ 发送者”绑在一起，造成五个窗口同时说话、项目进度与主动学习/自进化消息交错、GUI/TUI 各自读写 JSONL，以及用户必须等待当前任务结束才能继续交流。

新形态固定为：

`Channel → Application Service → Project → Job → Instance/Worker → Event Flow Runtime → Event → Evidence/Receipt`

- Project 是长期工作的第一对象；历史、目标、产物、下一步都归项目。
- Job 是一次可排队、查询、暂停或验收的后台委托。
- Instance 是专业视角和兼容执行容器，不拥有项目，也不是一个独立产品入口。
- Worker 是资源容量；实际并发仍由资源自适应 arbiter 决定。
- GUI、TUI、QQ 只是 Channel，共享同一应用服务和 Job 合同。
- Event 仍是唯一执行原语；按 Sprint 36 / ADR 0097 完成迁移后，应用服务将 Job 交给 pinned Event Flow，不再投递旧 Harness inbox，也不直接调用工具。

## 对话与后台工作

意图契约 v3 区分 `chat_reply`、`project_query`、`enqueue_work`、`modify_work`、`approval_response` 和 `cancel_or_pause`。明确的项目状态查询直接读取持久账本；需要实际行动的请求形成 Job 后后台执行。TUI 不再阻塞等待，QQ 在队列接收时只确认一次，GUI 保持可交互。

同一项目同一时刻只派发一个 Job；同项目后续 Job 保持 FIFO。不同项目可以同时派发，但是否启动进程仍取决于资源仲裁。Campaign 不参与生产项目续跑。

## 用户通知

完整 Event 进度保留在审计详情中。推送只用于新业务里程碑、有意义结果、人工审批、阻塞、Candidate 晋升/回滚或用户主动查询。后台 Job 不再重复发送“收到/开始/每一小步”。直接手动兼容任务仍保留逐步回执。

PDF 是里程碑或显式导出的项目产品，不是每个 Event 的固定副作用。主动学习结果先进入项目知识与证据；自进化结果进入 Issue/Experiment/Promotion 账；两者只有改变后续项目动作时才进入项目里程碑报告。

## 当前实现边界

- 已有 `partner/application/`：持久 Job、项目路由、同项目串行、跨项目派发、状态投影与通知策略。
- GUI 首页为项目工作台；TUI 是单一项目入口并提供 `/projects`、`/jobs`；QQ 统一登记 Job。
- Event、Harness、Receipt、Evidence、Candidate、现有项目目录和实例运行时没有重写。
- 跨 Bot App 的最终通知回送仍需以 origin-channel ledger 完成生产实机验收；QQ OpenID 不得跨 App 复制。

## 项目认知接缝（Sprint 32）

项目动作不再只按轮次或 Reward 选取。Selection 前构造一个证据约束的 cognition context：当前目标与未决问题、最新 Receipt、同项目已验证 trajectory、最近 belief revision，以及明确不具业务因果权的习惯/成长约束。事实重建、受控联想、反方攻击、候选发明、最终综合五角色基于它选择动作；终态后再由证据审计与信念修订两个角色更新认识。

唯一闭环仍然是：

`WorkItem → Selection + cognition → Event → verified terminal → Receipt/trajectory → belief revision → 下一 WorkItem Selection`

belief revision 不能自己创建 Worker，也不能直接修改生产策略。它只可对下一次 Selection 给出一次性、有证据的偏好；安全、授权、重复和价值硬门始终优先。
