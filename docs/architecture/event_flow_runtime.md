# Event Flow 运行时与认知旁支

状态：当前目标架构；Sprint 35 基础已落盘，最终生产迁移按 Sprint 36 / ADR 0097 执行  
日期：2026-09-11

## 一句话定义

Partner 的运行单位是 **Event**，任务的可恢复组织形式是 **Event Flow**；Task Queue 只负责排队与归属，Watchdog 只负责活性观察，前端只负责输入和投影，任何一层都不能偷偷替项目选择下一步。

## 四个边界

1. **Event**：一个有语义的工作检查点，拥有类型化输入、执行方法、终态 Summary、证据和下一候选。Event handler 不直接调用另一个 Event。
2. **Event Flow**：Event 的有向图。主干、并行旁支、条件分支和“父 Flow 暂停—子 Flow 执行—父 Flow 恢复”都由控制器持久化。
3. **Task Queue**：保留每实例任务队列；Task 新增 catalog/flow/current/ready/completed/suspended 字段。它不包含业务逻辑。
4. **Watchdog**：进程、任务租约、语义进展和交付租约的外部观察器。只在异常状态变化时写 `runtime.*` Event，不定时造任务、不做学习选题、不发周期消息。

## Event 的唯一终态合同

`EventEnvelope` 固定身份与上下文：catalog、flow、node、branch、attempt、project、job、instance、concurrency key。  
`EventSummary` 固定结果：headline、outcome、claims、evidence、artifacts、metrics、failure class/mechanism、三类 delta、production effective、semantic output、LLM trace/token、next candidates。

Event 完成时先写哈希链账本，再自动投影一条原始 Experience。投影失败不能改写 Event 真值。Lesson、Habit、Belief、Growth 的语义变更必须经过显式 Memory Event；一次运行成功不能直接变成“成长”。

## 标准项目主干

```text
用户消息
  → 意图观察（LLM）
  → 反向理解（独立 LLM）
  → 综合成可证伪契约（LLM）
  → 按项目召回经验/偏好/习惯/信念
  → 检查真实项目状态
  → 提出多个可证伪假设（LLM）
  → 反驳假设（独立 LLM）
  → 选择一个有界行动（LLM + 允许列表）
  → 执行一个真实项目能力
  → 机器验真
  → 基于终态反思（LLM）
  → 提取有证据 Lesson
  → 下一 Event 仲裁（LLM）
       ├─ 项目可继续：形成新一轮任务
       ├─ 外部知识不足：插入 active_learning 子 Flow，完成后恢复
       ├─ Partner 机制缺陷：插入 self_evolution 子 Flow，完成后恢复
       ├─ 等待真实外部条件
       └─ 项目目标完成
```

消息和 PDF 不是主干进展，它们是可并行的 presentation/delivery 旁支。只有新业务证据、需要人处理的阻塞、审批或最终结果才触发；普通 Event 仅留在本地时间线。

## 三条线路必须分开

- 项目推进：输出新的业务证据、代码、实验或被证伪结论。报告与发送不算推进。
- 主动学习：面向外部知识。问题必须会改变项目决策；依次经过多源检索、源码/论文正文阅读、claim 级交叉核验、采用 Candidate、下游匹配实验，再返回项目。
- 自进化：面向 Partner 自己。必须绑定真实 Episode，经过竞争根因、最小 Candidate、独立 critic、隔离 baseline/candidate、回归与回滚门。LLM 只能诊断和提出；模型自评不是晋升证据。

不再把三条线路统称为“RL”。经验驱动策略学习可以用历史 Reward 排序动作，但 Reward 来自真实终态，不能由 LLM 直接填写，也不能把 token、文件数、消息数和报告长度当奖励。

## Memory 如何进入运行

- 原始观察：每个 Event Summary 自动投影，append-only。
- Experience/Lesson：在反思后形成，带作用域、证据、置信度和反例。
- Habit：先是 candidate；只有跨 Episode 验证才能 activate。用于工作方式和用户偏好，不当科学事实。
- Belief：项目认识的版本化修订，下一轮选择前召回。
- Growth：能力声明，必须有真实改善证据且以后仍需重验。

召回是主干的一步；写入是终态后的显式 Event。Memory 不通过 Watchdog 定时自说自话。

## 消息与 PDF Flow

消息：是否通知 → 召回用户表达偏好 → 自然语言撰写 → 独立清晰度审查 → 渠道路由 → 发送 → ACK 验证。三条线路使用不同标志，但正文不套固定话术。

PDF 2.0：是否通知 → 收集真实来源 → 领域化提纲 → 图规划 → visualization.render → visualization.verify → 撰写 → claim 验真 → 中文图文渲染 → 质量审查 → 消息写作与独立审查 → 文字、关键图与 PDF 交付 → ACK 验证。绘图 Event 按真实输入类型运行，记录源文件、参数、测量值与渲染脚本哈希；图块在正文内明确定位，必需图缺失不能完成交付。重发可继承已核验正文与图计划，跳过重新撰写，不重跑业务。

通知门由控制器的 when_output 实际跳过整个发送后缀。已 ACK 的同请求进展才能参与去重；文本分段、图片、PDF 分别保存 ACK，附件重试不重复已确认部分。长等待消息由执行 Worker 基于当前任务状态产生，观察者不制造进展。详见 [图文交付实现与实测](../operations/illustrated_presentation_20260913.md)。

## 动态扩展

Catalog 在实例启动时构建并冻结，运行中的 Task 固定 catalog version；文件变化不会在半个 Task 中 monkey patch。重启实例后加载三种来源：

1. 仓库内建 Event；
2. `partner/events/extensions/*.event.json` 或工作区 `config/event_extensions/*.event.json` 的审计清单；
3. 已通过治理门且 `production_effective=true` 的 Candidate。

扩展清单只允许绑定已注册能力，不执行清单中任意 Python。没有面向普通用户的 Event 命令行。

## 目录收敛方向

Python 包最终保留：`application / runtime / event_fabric / events / event_flows / projects / memory / cognition / active_learning / self_evolution / governance / presentation / channels / domains / tools / integrations / evaluation / observability / resources / workspace`。  
当前 `mind`、`v2`、`meta`、旧 `workflow` 在逐 Event 迁移完且通过回归前作为兼容层保留；禁止再次往其中加入跨层大流程。运行状态、下载资料、浏览器 profile 和生成物只进 `partner_workspace`，不进源码包。

## 当前迁移边界

- Catalog、Flow state/store/controller/runner、Memory projection、标准 Flow 和 canonical Event 已实现。
- Application Job 已固定新 Flow/catalog 身份；旧 inbox/Harness 仍是当前实际执行适配器。
- 旧 v2 Event 作为兼容能力池保留，不再是新组合根。
- 小红书和视频的可信入口及完整实现已在 `partner/social_video`；新 Catalog 已列出细阶段，但现阶段发布动作仍由旧可信完整工作流负责，不能因有阶段名就声称所有阶段已独立生产验收。
- 本轮依用户要求没有运行测试、实例或 canary；可运行性和生产接管必须留到下一轮验收，不能由文档宣称。

## Sprint 36 最终收敛决策

上述旧 inbox/Harness/v2 仅描述 2026-09-11 实施前的现实，不再是目标架构。
ADR 0097 要求 Application Job 直接由 EventFlowRunner 执行 pinned Flow，canonical Event
不得再回调 `default_registry` 或生成 Harness Step。所有有效底层能力必须迁到
薄 Event Runtime 或 canonical Event，随后删除旧 Harness 生产路径。
