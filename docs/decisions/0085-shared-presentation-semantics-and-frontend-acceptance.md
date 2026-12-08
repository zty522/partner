# ADR 0085：三端共享展示语义与三闭环人工验收

**状态**：Accepted / implementation and production-channel canary passed  
**日期**：2026-09-09

## 决策

1. GUI、TUI、QQ 共享 `partner/interfaces/presentation.py`，统一展示项目推进、外部主动学习、Partner 自进化、受控等待和失败；展示层不得改变 Event 路由、Reward 或终态。
2. “主动学习”只用于面向外部知识的缺口—来源—综合—采用链。旧名为 `agent_active_learning_*`、实质诊断 Partner 自身失败的 Event，在用户界面归为“Partner 自进化”；历史机器 Event 名暂不改写。
3. PDF 底层证据路径和 hash 不变；仅渠道显示名改为中文且带类别，防止项目、学习和进化报告混淆。
4. TUI 的暂停/恢复必须调用权威 run-control；删除通过覆写 `active_plan.json` 假装停止的路径。
5. 修复从未可用的 GUI Dashboard：补齐缺失组件、呈现五实例状态、区分进程与 QQ、过滤内部控制标记，并加入正式导航。
6. 用户消息保留 manual-stable 的真实回执硬门，但每条只回答一个用户问题，抑制空心跳、重复结论和机器 ID。
7. Event 执行结果可能有 step/Event 两层 envelope；展示必须从已落盘 step result 恢复 typed domain fields，不能因为外壳只剩文件列表而丢失方法、来源、指标和 Candidate。
8. GUI/TUI 不以遗留 `qq_bot.pid` 判断 QQ。QQ 连通性读取 `qq_delivery_state.json`，实例跨命名空间存活读取有时限的新鲜 heartbeat；GUI 的按钮与 TUI 一样只调用权威 pause/resume，不再直接 spawn/kill Worker。

## 防回退

- 看到 `planning` 文件不等于实例仍在运行；必须联合真实进程状态。
- 04 不因实例编号自动算主动学习；采用效果验证可能是项目动作。05 也必须由 Event/上下文识别为自进化。
- 用户收到中文别名不代表底层文件被重写；Receipt 继续引用原始证据。
- `/quit` 不停止任务，`/pause` 不伪造任务完成，GUI 显示不计渠道 ACK。
- 三端体验验收不能替代三闭环业务成熟度验收。

## 当前证据

- 原 GUI Dashboard 导入真实报错：缺少 `StatusCard` 与 `EventPipelineWidget`；现已补齐并完成 1280×900 offscreen 实渲染。
- 生产 02 消息已显示具体方法、seed 和正负领域指标；04 区分外部学习报告与无 PDF 的知识衔接；05 显示 Candidate ID、改动假设和生产未生效边界。三类 PDF 均以中文渠道别名获 QQ ACK。
- TUI 实机已正确显示 04“主动学习 / 准备中 / QQ 已连接”，`/reports` 优先列出用户实际收到的中文附件名；GUI 新版真实进程已打开。
- 全仓回归 `1056 passed, 2 warnings in 158.56s`，0 failed。
