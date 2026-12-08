# Sprint 35：Event 流与认知运行时收敛

状态：结构实现完成；已开始五实例在线验收并修复首个运行时阻塞，尚未全量生产验收通过  
日期：2026-09-11

## Sprint 目标

把 Partner 从“多个大 Event、固定循环、后台机械重复”收敛成一种可理解、可组合、可恢复的 Event Flow 架构。先把项目推进、外部主动学习、Partner 自进化三条线路分别做精，再由同一个下一 Event 仲裁点按证据插入；消息、PDF、Memory 是旁支而不是项目主干。

## 本轮完成

1. 新增版本化 Event Catalog，Event 定义包含来源、版本、输入/输出、执行方式、超时/尝试、幂等、并发、权限和 artifact 合同。
2. 新增 Event Flow 定义、注册表、持久状态、父子暂停/恢复控制器和单节点 Runner。Job/Task 均可保存 Flow 状态，重启后不必重建整份 batch plan。
3. 建立 8 个标准 Flow：直接回答、项目迭代、主动学习、自进化、消息交付、PDF 报告、小红书创作、网页视频学习。
4. 项目主干拆成三遍理解、记忆召回、状态检查、假设、反驳、选择、执行、验真、反思、记忆和下一路由。
5. 主动学习拆成问题、来源计划、获取、正文阅读、claim 交叉核验、综合、采用 Candidate、matched 验证、信念更新和回归项目。
6. 自进化拆成 Episode 观察、竞争根因、最小 Candidate、critic、隔离、baseline/candidate、matched、promotion decision 和习惯候选。LLM 不拥有晋升权。
7. Event Summary 自动投影原始经验；Lesson/Habit/Belief/Growth 进入 append-only 分层 Memory。Habit candidate 与 active 分开，Growth 必须有证据。
8. 消息拆为通知判断、写作、critic、发送和 ACK；PDF 拆为来源、提纲、真实领域图、草稿、claim 验真、渲染、质量门和仅 PDF 交付。
9. Watchdog 被限制为进程/任务租约/语义停滞/交付停滞观察；只在异常变化时写 Event，不制造周期项目和消息。
10. 支持内建、操作员清单、已晋升 Candidate 三类 Event 来源；Catalog 启动冻结，重启加载，不提供用户 CLI。
11. Application Job 创建时固定 Catalog 与 Flow ID；canonical Catalog 接入 Harness registry，旧 v2 保留为迁移适配能力池。
12. 原独立 `partner_event_candidates` 的小红书/视频实现已经由更完整的 `partner/social_video` 和本 Sprint 的 Flow 定义覆盖，独立孵化目录退出。

## 明确不算完成的事项

- “代码已写完”不等于“生产已经接管”。当前 Application 仍通过旧 inbox/Harness 执行；新 Runner 尚未替换整条生产 executor。
- 小红书/视频虽然拥有细阶段 Catalog 和 Flow，发布仍复用可信完整工作流以保留 owner/account/hash/授权硬门。
- 本轮没有运行任何测试、导入检查、实例、QQ、GUI/TUI 或浏览器 canary，这是用户本轮的明确要求。
- 因此不能声称 Sprint 35 已通过验收，不能声称主动学习、自进化或长期运行已成熟。

> 后续决策：Sprint 36 / ADR 0097 已将“旧 Harness 暂作兼容层”改为明确的
> 完整退役目标。本文本节保留为 Sprint 35 结束时的实施起点，不是最终架构。

## 下一轮人工检查重点

1. Event 粒度是否像“积木步骤”而非微小函数，也不再是一次包完整流程的大 Event。
2. 三条线路在 Flow 图、Summary、消息和 PDF 命名中是否清楚分开。
3. Memory 是否只凭证据更新，Habit/Growth 是否避免一次成功就自我表扬。
4. Watchdog 是否完全退出业务选题与周期消息。
5. `partner/events` 是否只承载定义与 handler，`partner/event_flows` 是否只承载组合。
6. 接受结构后，再安排 syntax/import、聚焦、全仓、单项目 canary 和三端人工验收；不要一次性恢复五实例长跑。

## 退出门

本 Sprint 的代码阶段以“实现落盘且文档明确未验收”结束。生产退出门必须在下一轮逐项测试后另行记录，不能补写一个虚假的通过状态。

## 2026-09-11 清理后在线验收增量

- 清理记录见 `docs/operations/cleanup_20260911_event_convergence.md`；聚焦回归为 62 passed。
- 五个实例均通过 Application/Event 入口接收一条绑定各自 QQ 上下文的自然语言任务；每个 Job 固定三遍意图契约、Catalog 与 Flow ID。
- 01 最终完成后台浏览器截图与两次视觉判断，但动作选择先执行了一轮不必要的来源核验，路径效率仍需优化。
- 03 完成同预算积分器数值对照并生成曲线/PDF，但调度缺陷使 Job 终态投影滞后；PDF 还出现数学负号字形警告。
- 04 完成约 501 秒的外部主动学习 Event，包含问题缩减、来源 critic、证据提取、矛盾审议、grounded synthesis、中文编辑和采用 Candidate，中文 PDF 已获 QQ 文件 ACK。
- 动态容量 5→4 时曾错误终止 02/05 在途 Task；ADR 0096 已修复并真实复验“不再抢占”。02/05 以新 Job 重跑后均完成并取得 QQ PDF ACK。
- 02 真实 RDKit matched 对照再次否定 MaxMin 候选：骨架数 5→7、指纹多样性 +0.0370，但 QED -0.0290、SA +0.0581，四个期望方向的 bootstrap 区间门为 0/4，因此不晋升。
- 05 先形成 Candidate 缺口矩阵，再由 Receipt 选择第二个 Event；第二步从真实重复轨迹生成 `turn_parameter_sweep_v1` 代码 Candidate，并做同预算 MD 业务 canary。候选漂移 `5.1701e-05 → 5.6210e-05`（lower is better），因此被拒绝且 `production_effective=false`。这证明了“发现问题→LLM 候选→隔离业务对照→拒绝”的自进化负闭环，不证明已经越改越好。
- 01 的截图真实显示小红书 `300012` IP 风险页，视觉模型与 DOM 一致，登录状态只能判为 unknown；未编造登录成功，也未执行发布。
- 因为新 Event Flow Runner 尚未全面替换旧 inbox/Harness，当前验收同时验证了新入口元数据与旧执行层；不能把它描述为“纯新 Runner 生产接管”。
