# ADR 0089：最小认知内核、四维终态与单一继续执行者

状态：Accepted  
日期：2026-09-10

## 背景

Sprint 30 后台静默策略与旧 manual delivery 合同相互冲突，导致真实领域 Event 被判失败并反复触发自进化。Application Job、Task、Receipt、native state 和 Event Fabric 又各自重算终态，使同一事实出现多个答案。

## 决定

1. 所有新终态必须返回四维完成契约：执行、验证、通知、发布。`work_accepted` 是 Task/Application 的唯一接受依据。
2. 用户要求交付的手动文件任务仍需渠道 ACK；经过原生 Event 白名单且产物完整归档的后台工作，以本地观察完成，通知记 `skipped_by_policy`。
3. 业务 Candidate 被证伪是有效实验终态，不是 Partner 框架错误。只有机制级 Issue 才能触发 Partner 自进化观察。
4. WorkItem 是请求身份，Event 是 append-only 运行事实，Receipt 是项目交接事实；GUI/TUI/QQ 和 Application Job 只能单向投影，不重算真值。
5. `work_item_runtime_v1` 是唯一生产 continuation owner。Campaign、cron、Research Loop、self-heal 和旧 continuous Events 不得自动续项目。
6. 复杂项目选择必须运行 observation、counter-read、synthesis 三个独立 LLM 角色；LLM 可提出假设，白名单、授权、证据和晋升仍由代码硬门控制。
7. desktop inbox 是恢复日志，不是可提前清空的瞬时队列。只有 USER_MESSAGE 完成路由后才能写持久 seen ACK。

## 后果

- 后台不发 QQ 不再污染 Reward；QQ 成功也不能把 Candidate 变成 production effective。
- 负业务 Reward 可以与 `work_accepted=true` 同时存在，分别回答“实验是否有效”和“候选是否更好”。
- 中途重启优先产生可重放/可归约记录，而不是静默丢消息。
- 旧历史状态和错误终态不改写；修复效果只由新 Job、Task、Receipt 和 Event 证明。
- 旧 learn-trigger 不再由实例入口启动；历史 Campaign 实例不得登录自启。native supervisor 只可显式启动，且发现 legacy continuation 开关即 fail-closed。

## 验收

02/04/05 有界黄金链通过；02 新生产 Job `job_8a3fa6ff6b6146b5` 完成并形成 Receipt。候选未改善时 Reward 为负、publication 未请求、Task 仍正确 done。Event Fabric 四本哈希链验证通过。Studio 默认投影排除 acceptance-only 事件，但审计查询仍可读取；最终全仓回归为 1095 passed。

## 未决定

本 ADR 不授权无界自动代码修改、不证明长期主动学习或自进化成熟，也不直接删除旧模块。物理退役须先完成引用审计和迁移 fixture。
