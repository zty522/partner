# ADR 0098：Sprint 36 纯 Event 生产切换与三端重构

状态：Accepted  
日期：2026-09-12

## 决策

Partner 的唯一生产执行架构改为：Channel Adapter 只提交 Application Command，Application Service
创建持久 Job 并固定 Event Catalog/Flow，InstanceHost 维护通道连接，EventWorker 在动态资源门下逐个执行
EventFlowRunner 节点。项目推理、主动学习、自进化、记忆、消息和报告都由 canonical Event/Flow 表达。

旧 Harness 不作为兼容或回退路径保留。退役源包括 mind Harness/Executor、Harness Core、批量 Planner、
v2 执行 registry 和旧 GUI/TUI 实现。历史账本与文档可以提及旧名字，但不得被生产导入。

三个前端共享 `PartnerApplicationService` 与 `ApplicationReadModel`：GUI 是现代项目/对话工作台，TUI 是
Textual 对话工作台，QQ Bridge 只做传输、退避和 ACK。普通产品面默认折叠技术 Event，且不显示本地路径、
内部 ID 或模型 reasoning。

## 关键真值边界

1. QQ 文件入队只表示 accepted，不表示 delivered；真实渠道成功另写 `delivery.channel_ack`。
2. Worker 崩溃后只恢复有终态 Summary 的节点；未知状态的非幂等 Event 不自动重放。
3. 项目可按 Selector 证据暂停并插入主动学习或自进化子 Flow，子 Flow 终态后恢复父 Flow。
4. LLM 可以诊断、反驳和提出 Candidate；只有隔离 baseline/candidate 机器证据能支持晋升。
5. 没有 trusted matched result 时实验继续形成 `inconclusive/rejected` 终态，生产保持不变。
6. 暂停/取消只在 Event 安全检查点生效，不中断一个可能已经产生外部副作用的非幂等调用。

## 验收证据

- 静态生产导入图：74 个模块，无退役运行时导入。
- 全仓 pytest：554 passed、3 skipped、0 failed；跳过项为环境条件测试。
- GUI：PySide6 offscreen 1440×900 真实渲染并人工查看；旧历史 reasoning 隐藏。
- TUI：Textual `run_test` 成功挂载，6 个项目项与自然语言输入存在。
- 生产：`direct_answer` Flow 9/9 节点完成、共 9,162 tokens；MiniMax prompt/completion/total token 逐 Event 入账；
  最终文本由独立 critic 从系统口吻改成自然回复。
- 通道：唯一 systemd 服务 active；01–05 QQ delivery state 全部 ready。

## 后果

旧架构专用测试被删除，而不是 skip；仍受支持的治理、记忆、Candidate、BDK、Application 与 Event 测试
继续运行。历史脚本不得再假定 v2/Harness 可调用。长期业务改善仍需跨轮真实项目 matched evidence，不能由
本 ADR 或 UI 验收推导。
