# Sprint 29：统一后台项目运行时与前端重构

状态：Core implemented / production channel acceptance in progress  
日期：2026-09-10

## 目标

让用户只面对项目和对话，不再管理五个互相割裂的实例；任务在后台按项目顺序运行，用户随时可以继续聊天或追加任务。

## 工作包

- [x] 建立统一 Project/Job application service。
- [x] 同项目串行、跨项目可并行，并继续服从资源动态仲裁。
- [x] TUI 取消发送后阻塞，增加全局项目与 Job 查询。
- [x] GUI 默认打开项目工作台，将实例降级为运行资源。
- [x] QQ 入口先形成 Job 再投递 Event，并立即返回一次队列回执。
- [x] 意图契约升级为 v3，区分聊天、查询、委托、修改、审批和暂停。
- [x] 增加里程碑通知与 PDF 生成策略；后台任务抑制重复逐步推送。
- [x] 跨专业角色最终结果回到原 Bot 的持久 origin-queue 合同与回归测试。
- [ ] 生产 QQ 对上述 origin-queue 的真实 ACK 验收（必须尊重 Bot App OpenID 隔离）。
- [ ] 用户对 Windows GUI 视觉和交互主观验收。

## 完成门

核心代码和全仓回归通过并不等于生产体验完成。只有真实 QQ、GUI、TUI 各完成一次“投递→后台 Event→真实结果→原 Channel 终态”，且同一项目第二项没有抢跑，才可将本 Sprint 标记 Done。
