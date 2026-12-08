# Sprint 30：Event Fabric 与 Partner Studio

状态：Core implemented / production acceptance running  
日期：2026-09-10

## 用户结果

Partner 在后台按项目做事；所有动作都有完整本地 Event 记录，但 QQ 不再成为不断滚动的运行日志。GUI 能一眼区分项目推进、外部主动学习和 Partner 自进化，并点开查看结论、证据、产物与下一 Event。

## 工作包

- [x] 找到 QQ 洪流的真实生产路径与账本证据。
- [x] 建立六系列 Event Fabric、强制结构化 Summary 和哈希链账本。
- [x] 建立可多选但按 concurrency key 互斥的 Selector Event。
- [x] application message/intent/dispatch/terminal 接入 Fabric。
- [x] instance-native 直达治理轮次接入本地 Event Summary。
- [x] 后台原生轮次关闭逐阶段 QQ 广播；保留手动任务回执。
- [x] TUI 改为安静入口并增加 `/events`、`/event`。
- [x] 从空白组件树重建 Partner Studio，默认 launcher 切换至 Studio。
- [x] 新 Studio 进程与 1460×900 离屏实物渲染通过；用户主观视觉验收待反馈。
- [x] 重载生产并观察多个连续原生终态：01/03/04/05 无阶段 QQ 增长，Fabric 持续增长；02 一次真实依赖失败只发 blocker。
- [ ] 将非直达 Batch Harness 的每个 step lifecycle 逐步投影到 Fabric（当前 application terminal 与原生治理主路径已接）。
- [x] Job 派发与 instance-native 续轮都必须先获得 Selection receipt；当前为可复算规则 selector。
- [ ] 在确定性安全边界内增加 LLM 对多个下一 Event 候选的语义排序；不得绕过 prerequisite/concurrency/authorization。

## 验收门

1. 同一个原生后台轮次在 QQ 上产生 0 条阶段消息，且 `summaries.jsonl` 存在终态、结论、产物和三类增量字段。
2. 手动发起的文件读取任务仍能看到收到、步骤和真实终态，不能因静默策略回归。
3. GUI 在 1366×768 以上无重叠，项目切换、Event 过滤、Inspector 和提交可用。
4. TUI 提交不阻塞，默认不刷后台日志，Event 可查询。
5. 全仓回归为 0 failure；真实渠道 ACK 未做时必须写“未验收”，不能用本地账本代替。

## 下一收敛面

Event Fabric 稳定后，把项目迭代、知识缺口和系统 Issue 各自的 Summary 转换为类型化候选；随后由 LLM 提议、确定性边界校验、隔离执行、Critic 与业务指标共同决定下一 Event。不得先做无界自动代码修改。
