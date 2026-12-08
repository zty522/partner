# ADR 0088：Event Fabric 与 Partner Studio 重构

状态：Accepted / production reload pending  
日期：2026-09-10

## 背景

Sprint 29 统一了应用入口，但生产 `instance_native` 仍沿直达治理分支把每个有界轮次拆成六次 QQ 投影；终态又立即触发下一轮。2026-09-10 的真实 dialogue ledger 显示 01/02 等实例连续发送“收到、开始、执行、新结果、PDF、完成”，因此通知策略虽存在却没有控制真实发送路径。旧 GUI 同时仍是多页日志面板的重排，不能解释项目、学习和自进化之间的关系。

## 决定

1. 建立 `partner/event_fabric/`，统一 EventEnvelope、EventSummary、EventSelection、append-only hash ledger、并发选择和前端安全投影。
2. 所有终态 Event 强制结构化 Summary；Selector 可选一组不同 concurrency key 的 ready Event。
3. `instance_native` 直达治理轮次改为 local Event projection：报告文件保留为本地产物，不虚构 QQ ACK；普通手动任务协议不变。
4. TUI 默认安静，不启动覆盖输入行的后台日志 monitor；细节由 `/events`、`/event` 查询。
5. 废弃旧 `modern` 主窗口作为默认产品入口，新增独立 `studio` GUI。Studio 只读取 application service 和 Event Fabric，不扫描五实例聊天拼状态。
6. “尽量不真人验证”只适用于只读、隔离、可回滚动作。外部发布、凭据、不可逆生产晋升等安全边界不取消。

## 兼容与边界

- 不重写历史 Event/Receipt/Episode/EvolutionExperiment。
- 不将 GUI 变成 executor，不建立第二任务队列。
- 旧 GUI 代码暂存为 fallback，默认 launcher 不再引用；完成一个稳定窗口后再决定移除。
- 本 ADR 只证明事件协调合同、后台静默投影和新前端可运行，不证明主动学习或自进化已经达到长期成熟。
