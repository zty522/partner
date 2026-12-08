# ADR 0087：Project-first 应用层与三端收敛

状态：implemented, production canary pending  
日期：2026-09-10

## 决定

Partner 的上层产品模型从“选择一个实例并和它聊天”改为“面向持久项目对话和委托后台工作”。GUI、TUI、QQ 必须调用 `PartnerApplicationService`；实例 inbox 只保留为应用服务到 Event runtime 的兼容适配器。

不以重写底层 Event/Harness 的方式完成本次变更。`manual_stable` 的直接任务兼容协议保留；带 `partner_job_id` 的后台 Job 使用一次队列确认加有意义终态，详细步骤只在审计/UI 展开层显示。

## 原因

把实例当产品对象会迫使用户管理五套消息流，且把“哪个 Bot 收到消息”误当成“哪个项目应该执行”。这既不利于长期项目承接，也让主动学习和自进化变成与业务并列的周期报告。Project-first 能保持对话响应、后台连续推进和账本边界。

## 不变量

- Event-first；应用服务不执行工具。
- 同项目串行，跨项目并行服从动态资源容量。
- OpenID、Cookie、凭据不跨实例复制。
- 项目、主动学习、自进化分别记账；不以消息或 PDF 数量计进展。
- Candidate 仍需隔离验证、Critic、回归和可回滚晋升。

## 验收

- 单元验收覆盖三端统一 Job 合同、语义项目路由、同项目串行/跨项目并发和通知/PDF 门。
- GUI 必须真实渲染项目首页；TUI 提交后必须立即返回输入循环。
- 生产实机还需验证：跨专业角色执行后最终结果返回原始 Channel，且不会重复发送底层步骤。

