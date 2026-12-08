# Sprint 36：纯 Event 生产迁移与三端重构

状态：Implemented / production canary passed；等待用户三端主观验收  
日期：2026-09-12

## 一句话目标

让 Partner 的生产执行权完整从旧 `batch_plan / PlanExecutor / default_registry / Harness`
迁到可恢复的 Event Flow Runtime，然后基于同一份项目、Job、Event 和交付真值，
重新建造 GUI、TUI 和 QQ 三个产品表面。

## 用户要求的范围

1. 完整迁移生产主链，不再保留旧 Harness 作为运行或兼容路径。
2. GUI 和 TUI 不在旧实现上继续修补；新版完成验收后删除旧版。
3. GUI、TUI、QQ 全部重新设计并切换到共享 Application 读写合同。
4. PDF 继续沿用已改善的领域化流程，本 Sprint 重点重做用户消息；PDF 不得代替清楚的文本结论。

## 工作流 A：旧 Harness 完整退役

### A1. 新的唯一运行主链

```text
Channel Adapter
  → Application Service
  → Job + pinned Catalog/Flow
  → Event Scheduler
  → EventFlowRunner
  → canonical Event handler
  → EventSummary + Evidence
  → Next Event Selector
  → 下一节点 / 子 Flow / 终态
```

以下路径不再出现在生产调用图中：

```text
batch_plan
HarnessStep / Harness MicroPlan
PlanExecutor
run_harness_plan
default_registry
legacy.v2 Event compatibility bridge
```

### A2. 新 Event Runtime 必须补齐的底层能力

Event 不能自己执行自己，所以仍需要一个薄运行内核，但它不参与项目思考、
学习选题、消息写作或下一步决策。迁移前必须补齐：

- pinned Catalog 和 Flow 版本执行；
- ready node 调度、依赖、并行键和资源自适应入场；
- Event 级超时、取消、有界尝试和幂等契约；
- 权限、砂箱、外部写操作和人工授权门；
- 进程崩溃后按已持久 Event 终态恢复，不重放已确认副作用；
- Claim、Artifact、Evidence、Receipt 和渠道 ACK 真值门；
- 父 Flow 暂停、子 Flow 插入、子 Flow 终态后恢复；
- 观测、token/成本、错误责任和机制归类。

### A3. 旧代码处理规则

- `partner/mind/harness.py`：能力逐个迁移后删除，不保留生产兼容模式。
- `partner/harness_core/`：业务决策转成 Event；纯技术原语迁入 `partner/runtime/`、
  `partner/evidence/`、`partner/delivery/` 等明确目录，原包最终删除。
- `partner/v2/`：所有有效 handler 改为 canonical Event；未引用历史能力在清单审计后删除。
- `partner/mind/executor.py`：不再拥有批量规划、消息、报告、学习和项目续跑流程；
  如无独立必要则删除，否则只留薄入口。
- `manual_runtime` / `instance_native_runtime`：收敛为 `InstanceHost + EventWorker + ResourceScheduler`，
  只承担常驻、排队、资源和恢复，不再内嵌业务流程。

### A4. 禁止“名字换了，路径没换”

canonical Event 不得再通过适配器回调 `default_registry` 或生成 Harness Step。
新 Flow 也不得只写 ready node 状态，却将真实任务另行投递给旧 inbox executor。

## 工作流 B：三端共享的产品合同

三个前端不是三个 Agent，也不各自理解用户或生成结果。它们共用：

- `ApplicationCommand`：用户原话、来源、会话、项目指向和附件；
- `IntentContract`：三遍理解后的目标、约束、授权、证据和完成条件；
- `JobView`：排队、正在做什么、当前阻塞、新增什么、下一步；
- `UserUpdate`：面向人的结构化进展事实；
- `ArtifactView`：PDF、图片、代码、数据和来源的预览与证据；
- `EventDetail`：默认折叠的技术时间线，供调试和审计。

前端只能读投影并发送 Application Command，不直接改 Event、Reward、Receipt、
Candidate 或项目状态。

## 工作流 C：GUI 全新设计（已实现）

### C1. 产品定位

GUI 是“与长期研究伙伴协作的桌面工作台”，不是监控仪表盘，也不是五个 Bot 的控制面板。
默认首屏必须让用户立即明白：我们在做哪个项目、Partner 现在在干什么、本轮新增了什么。

### C2. 信息架构

```text
左侧：项目与会话
  - 项目列表、未读里程碑、可控等待

中间：对话与工作流
  - 自然对话
  - 当前 Job 的简明运行条
  - 可展开的项目 / 主动学习 / 自进化支线
  - 产物、图片和 PDF 预览
  - 始终可输入，后台 Job 不阻塞交谈

右侧：按需打开的上下文抽屉
  - 目标与验收条件
  - 证据与来源
  - Event 详情
  - 资源与权限
```

### C3. 交互规则

- 以对话和项目为主，Event 是可展开的证据，不是满屏卡片。
- 技术日志、Event ID、strategy ID、本地绝对路径默认隐藏。
- 项目推进、外部主动学习、Partner 自进化使用三种稳定视觉语义，但不用大段固定模板。
- 展示“正在做的动作 + 对象 + 为什么有用”，不展示无信息的“思考中”。
- 支持暂停、取消、改变优先级、追加约束；操作通过 Application Event 记账。
- 应用内的网页操作仍只在后台 Edge 执行，界面展示截图和真实状态，不抢用户前台。

### C4. 视觉原则

- 简洁、安静、内容优先；避免大量渐变、发光、密集指标卡和 emoji 导航。
- 中文 UI 优先，建立字号、间距、色彩、图标和状态 token，同时支持浅色/深色。
- 统一 SVG 图标，不用字符图标代替完整视觉系统。
- 先出低保真线框、视觉稿和真实数据原型，再进入生产组件。

### C5. 旧 GUI 删除门

新 GUI 通过启动、空状态、多项目、运行中交谈、产物预览、失败恢复、
高 DPI 和 Windows 可见验收后，一次删除 `desktop_gui/gui.py`、`gui_qt.py`、`modern/`、
当前 `studio/` 及相关旧测试；launcher 只指向新实现。

## 工作流 D：TUI 全新设计（已实现）

### D1. 产品定位

TUI 是终端中的对话式工作台，不是一组临时 slash command 和 JSONL 查看器。

### D2. 默认布局

```text
标题栏：当前项目 · 连接状态 · 动态资源
主区：用户/Partner 对话 + 折叠的工作进展
侧栏：项目、Job、产物（可隐藏）
底部：多行输入器 + 当前授权/执行提示
```

### D3. 核心行为

- 输入自然语言即可；命令面板只用于切项目、查工作、暂停和帮助。
- 流式刷新来自统一 `JobView/UserUpdate` 投影，不轮询多个旧 JSONL 自行拼真值。
- `Ctrl+P` 切换项目，`Ctrl+J` 打开 Job，`Ctrl+E` 展开 Event 证据，`Ctrl+O` 打开产物；
  具体键位可在原型验收时调整。
- 长日志、调试字段和模型 token 只在 Event 详情中展开。
- 后台 Job 运行时继续接收新对话和新 Job，不阻塞输入。

### D4. 旧 TUI 删除门

新 TUI 通过交互输入、项目切换、后台 Job、Event 折叠、产物打开、暂停/恢复、
断线恢复和中文宽度验收后，删除旧 TUI 入口与相关展示分支。

## 工作流 E：QQ 交互与消息重新设计（已实现）

### E1. 两种消息节奏

1. **用户当场委托**：收到并复述真实目标 → 每个有意义实际步骤的开始/结果 → 最终结论。
2. **后台长期项目**：接受委托 → 新业务里程碑/需人处理的阻塞/最终结果；
   普通 Event 进度只留在 GUI/TUI 时间线。

节奏由意图契约和任务归属决定，不由 QQ bridge 猜测。

### E2. `UserUpdate` 语义

机器内部保留结构化字段，但用户文本必须是自然写作：

- `kind`：accepted / progress / milestone / learning / evolution / blocked / completed；
- `subject`：在做的对象；
- `action`：真实执行了什么；
- `finding`：得到什么新信息；
- `meaning`：对项目或 Partner 有什么影响；
- `next`：接下来会真实执行什么，或为何停下；
- `evidence`：可审计来源，默认不向普通文本暴露内部路径；
- `line`：project / active_learning / self_evolution，只决定短标志，不决定文案模板。

### E3. 写作 Event

```text
presentation.notification_decide
  → memory.user_preference_recall
  → presentation.message_compose（LLM）
  → presentation.message_critic（独立 LLM）
  → presentation.message_deduplicate
  → delivery.channel_route
  → delivery.send_text
  → delivery.verify_ack
```

compose 必须获得用户原始意图、当前项目、本次真实增量、上一条已发消息和表达偏好。
critic 要拒绝模板腔、无信息进度、未解释术语、重复结论、把学习说成项目成果，
以及把文件发送说成业务成功。

### E4. 用户可见样式

只保留一个短类别标志，正文自然表达：

```text
【项目】我已经把 MaxMin 和当前基线按相同预算重新跑了一次。
骨架多样性提高了，但 QED 和 SA 同时变差，4 个统计条件都没过，
所以这个方案不会加入生产动作池。我下一步会检验问题是否来自单目标选样。
```

```text
【外部学习】为了判断如何避免 Agent 对重复失败反复重试，我读取了
Claw-Eval 的 4 个核心文件，并与一篇 Lean 验证论文做了 claim 级交叉检查。
目前只能确认“外部验证器可以提供独立终态”，还不能证明它会改善 Partner。
```

```text
【系统改进】我针对“同一语义结果反复执行”提出了一个最小代码候选，
但同条件对照中的分子动力学漂移反而更大。候选已拒绝，生产代码没有改变。
```

禁止默认出现：“执行总结”、“关键结果”、“1/4”、“Event xxx 已完成”、
内部 ID/路径堆叠，以及没有新信息的“正在思考”。

## 工作流 F：PDF 与三端的边界

- PDF 只在项目里程碑或用户明确导出时生成。
- QQ 默认只发 PDF，其他机器文件留在 GUI/TUI 产物区。
- 文本消息必须先说清结论，不能只说“详见报告”。
- 项目图由项目 Event 生成，网页图由后台浏览器 Event 截取；PDF Event 不制造装饰假图。
- PDF 报告、主动学习报告和 Partner 自进化报告使用不同中文名称和内容结构。

## 实施顺序

1. 冻结新 Harness 功能，生成旧调用图与 canonical Event 迁移清单。
2. 补齐薄 Event Runtime，完成单 Event、DAG、子 Flow、重启恢复和副作用幂等。
3. 迁移所有有效 handler，去掉 `project.action_execute → default_registry` 桥。
4. Application 直接投递 Flow ready node；实例 Worker 直接执行 EventFlowRunner。
5. 用直接回答、真实项目、主动学习、自进化、PDF、QQ ACK 做六条端到端迁移验收。
6. 删除旧 Harness/v2 包和死测试，以静态零引用门防止回流。
7. 冻结后端 `ApplicationCommand / JobView / UserUpdate / ArtifactView / EventDetail` 合同。
8. 独立完成 GUI 线框和视觉原型，用真实投影数据验收后实现。
9. 独立完成 TUI 交互原型，验收后实现。
10. 实现 QQ `UserUpdate` 写作/批评链，再进行三端同一 Job 投影验收。
11. 新 GUI/TUI 通过后删除旧实现；最后开单实例可回滚 canary，不直接开五实例长跑。

## 验收门

### 纯 Event 生产门

- 生产 Python 对 `partner.mind.harness`、`partner.harness_core`、`run_harness_plan`、
  `PlanExecutor`、`default_registry` 和顶层 `batch_plan` 路由为零引用。
- 新 Application Job 的每个执行终态都能从 Flow node 追溯到 EventSummary 和 Evidence。
- 强制终止 Worker 后可恢复，已 ACK 消息、已发布操作和已写产物不重放。
- 项目、主动学习和自进化三条真实 Flow 都能子流插入、恢复原项目并形成独立账本。

### 消息门

- 用户不看 PDF 也能说出：做了什么、得到什么、是项目/学习/系统改进中的哪一类、接下来做什么。
- 同一结论不在一轮内发送多次；无新信息 Event 不产生 QQ 消息。
- 不使用一套固定句式填充不同项目；不暴露内部术语和路径。
- 失败消息说明失败对象、原因、影响和真实下一步，不把内部错误归给用户。

### GUI/TUI 设计门

- 在写生产界面前提供空状态、运行状态、多 Job、主动学习插入、自进化拒绝、
  阻塞、PDF/图片产物和重启恢复的原型。
- 用户主观验收原型后才进入实现；不用测试通过代替视觉和交互验收。

## 实施终态与证据（2026-09-12）

- 生产入口已切换为 `InstanceHost → EventWorker → EventFlowRunner`；Application 直接创建并固定
  Catalog/Flow，不再写旧 desktop inbox。
- 旧 `mind/harness.py`、`mind/executor.py`、`planner/` 批量规划器、`harness_core/`、`v2/`
  执行包及旧 GUI 源码已删除；CI 静态门遍历 74 个生产模块，确认无退役运行时导入。
- 项目主流、外部主动学习子流、自进化子流均能持久执行和恢复。无真实 matched runner 结果时，
  自进化明确输出 `inconclusive/rejected`，绝不把 LLM 建议当作晋升证据。
- GUI 已重建为项目/对话工作台；TUI 已重建为同一读模型的 Textual 工作台；QQ 只承担
  Application intake、队列通知、PDF 发送、退避和真实 ACK。
- GUI/TUI/QQ 共用 `ApplicationReadModel`；默认只展示 canonical 的有意义 Event，历史控制器噪声、
  本地路径、内部 ID 和模型 reasoning 不进入普通视图。
- 暂停、继续和取消经 Application control request 在 Event 安全检查点生效；在途非幂等 Event
  不会被粗暴杀死。
- 全仓回归 `554 passed, 3 skipped`；生产本地 `direct_answer` canary 完成 9/9 节点，MiniMax token
  共 9,162、已逐 Event 入账且无 `<think>` 泄露；5 个 QQ Bot 均恢复 `ready`。

## 仍需用户主观验收的边界

- 代码和机器门已经完成，但 GUI 的视觉偏好、TUI 的中文终端观感、QQ 的真人阅读体验仍由用户验收；
  “机器通过”不替代主观产品验收。
- Sprint 36 完成的是执行架构与三端迁移，不代表长期项目效果、自进化业务 uplift 或主动学习下游
  uplift 已因此自动成熟；这些仍遵守原有 matched evidence 门。

## GUI 日常使用细化（2026-09-12）

- 启动尺寸不再写死为大窗口：按可用屏幕的 82% 计算，并限制在 `940×620` 至 `1180×760`；启动时
  居中，证据栏默认收起，可用 `Ctrl+E` 随时展开。
- 卡片不再覆盖系统鼠标指针。基础设置入口位于顶部“设置”，也可用 `Ctrl+,` 打开。
- 设置分为常规、Agent、API 三页，分别管理工作区与界面偏好、执行后端与模型、各 API Provider。
  API 密钥永不回显，空白表示保留，清除必须显式勾选；配置写入真实运行配置而非 GUI 私有副本。
- 更改模型/API 后，已经运行的后台进程需重启后加载；只切换 GUI 工作区时当前窗口立即刷新数据源。

## 三端启动与使用

```bash
cd ~/partner
python -m partner desktop --workspace ~/partner_workspace
python -m partner tui --workspace ~/partner_workspace
```

QQ 不需要另开五条执行器；`partner-instance-native.service` 同时维持 01–05 Channel Host，实际 Event
并发由本地 CPU、load、内存和待处理 Job 动态决定。检查服务只需：

```bash
systemctl --user status partner-instance-native.service
```

三个界面都可以直接输入自然语言。GUI 的后台工作抽屉提供暂停、继续、取消；TUI/QQ 可输入“暂停任务”、
“恢复任务”或“取消任务”，Application 会对当前项目最近的活动 Job 生成安全检查点控制请求。
- 不因为换了前端就宣称主动学习、自进化或长期改善已成熟。
- 不在本 Sprint 重写已经通过真值门的领域 PDF 引擎。

## 相关实施蓝图

- `docs/architecture/legacy_harness_retirement_map.md`：旧模块逐类归属、切换切片和删除门。
- `docs/architecture/three_surface_experience.md`：三端共享数据合同、GUI/TUI 文字线框、
  QQ 消息节奏、示例和质量门。
