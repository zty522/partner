# ADR 0094：资源自适应监听槽与项目上下文意图 Event

状态：accepted  
日期：2026-09-11

## 问题

生产配置中的 `instance_native_max_active=1` 把资源自适应调度重新压成单槽；同时，BLOCKED 项目会被排除出进程槽，导致任务停止与 QQ Bot 离线被错误绑定。用户为了让短指令可执行，还被迫把验收合同、项目背景和下一步写进每条消息，绕过了已存在的三遍意图 Event。

## 决策

1. 删除生产工作区的固定并发覆盖值。有效容量每个 watchdog sweep 根据逻辑 CPU、五分钟负载和 `MemAvailable` 重算，范围为 1–5。
2. 排队优先级为：显式用户/Application 工作、可继续项目、仅监听的 BLOCKED Bot。资源有余量时，BLOCKED 项目仍保持 QQ 连接，但不得因此自动播种项目动作。
3. 新增 `instance_native_auto_continue`。手动验收窗口设为 `false`：02–05 Bot 在线，只接收用户工作，不自动续跑；恢复长期自治时须显式改为 `true` 并重新验收。
4. 三遍 `interaction.intent_enrichment` 接收接受消息的实例、项目 Brief/State 和最新 Receipt。短消息如“继续上次实验”由 LLM 依次观察、反向审议、综合成最小可证伪 Event 合同。
5. 项目历史只用于理解与选择下一步，不能冒充本轮新证据，也不能扩大删除、发布、账号或生产写入权限。

## 当前生产状态

- 01 由小红书/视频验收会话临时独占，本会话不得暂停、重启、调度或终止其视频子进程；02–05 属于本轮手动验收范围。
- 01–05 均由唯一 `partner-instance-native.service` 监管，并完成各自 QQ WebSocket `Bot ready` 验证；跨会话不得执行 `pause all` 或重启共享 supervisor。
- 2026-09-11 18:24 的资源估计为 5 槽；生产不再存在操作员单槽覆盖。
- 当前为 listener-only 手动验收窗口，不是长期自动项目运行。

## 验收

- 最终聚焦回归：87 passed；全仓回归遇到既有社交视频转写 worker 等待，以 `docs/testing/last_pytest.txt` 的诚实状态为准。
- 意图测试验证三轮 prompt 均含最新 Receipt，而不是只看到孤立原句。
- 调度测试验证容量紧张时显式工作优先于 BLOCKED 监听器，容量充足时监听器保持在线且状态仍为 BLOCKED。
