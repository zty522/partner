# Sprint 23：证据质量与真实自进化门

**状态**：主体实现完成，长期纵向证据进行中  
**日期**：2026-09-08

## 目标

把“多调用 LLM”“生成 Candidate”“项目跑了很多轮”收紧成三条可区分的事实链：02 是否产生可复算的业务改善，04 是否从高质量外部证据形成安全 Candidate，Partner 是否能在反例出现时拒绝并回滚自身修改。

## 已完成

- [x] API 调用中央审计增加实例、项目、任务、Episode、Event 和 purpose；监控显示精确 provider token。
- [x] 原生 Event marker 跳过冗余意图分类；普通手动消息行为保持不变。
- [x] 02 增加四类选择算法、同数据 replicate、指纹多样性/QED/SA/scaffold 指标、真实图和历史表。
- [x] 02 保留旧合同的两次 falsified 结果，并用新合同在新 seed 上区分 MaxMin 与 round-robin。
- [x] 代码 Candidate 增加业务 canary 和独立 critic 硬否决；发现旧错误晋升后完成回退与 append-only 失效记录。
- [x] 04 增加仓库质量召回、arXiv 官方 PDF 回退、证据深度图、adoption allowlist 修复及 source-quality 前置门。
- [x] 04 将执行完成与证据采用门拆开；`evidence_incomplete` 是合法负向学习终态，不再触发同参数整轮重试。
- [x] 三账本修正：外部 scout 只增加 `learning_progress`，不增加 `business_progress`，并为既有误分类记录 append-only correction。
- [x] 01/04 的 Windows Edge profile 改为 Partner 专用共享会话；本地 DOM 已确认小红书登录。
- [x] GUI/TUI/QQ 继续共用 Event-first inbox 与真实 ACK，不恢复 `_force_run` 旁路。

## 尚未完成、不得提前宣称

- [ ] 02 需要更多不连续 seed、scaffold holdout、置信区间与下游 docking/合成可行性证据；当前 MaxMin 不能晋升生产。
- [x] 04 已完成一次仓库质量与论文全文深度门通过的生产轮，并交付真实 PDF。
- [ ] 该轮 adoption 目标不在代码白名单而被诚实拒绝；仍需出现一个来源充分、目标合法的 proposed Candidate，才进入隔离代码 diff。
- [ ] 01 远程视觉截图验收需要用户明确授权可能含账号信息的页面截图发送给外部视觉模型。
- [ ] 跨日期 Reward 趋势仍不足，不能称传统深度 RL 或长期自进化成熟。

## 运行策略

生产仍只启用 02/04。每个实例在终态信号后立即推进下一个 Event；无 Campaign 定时刷消息。资源检查决定实际并发但配置上限为 2。失败、否证、等待证据均进入账本；只有新的真实输入或受支持 Candidate 才改变动作池。

## 回归与生产装载

- 最终全仓回归：`996 passed, 2 warnings in 133.24s`。
- 2026-09-08 22:41 完成原生服务优雅重启；生产仅有一个 02 与一个 04 进程，新证据质量/账本代码已装载。
