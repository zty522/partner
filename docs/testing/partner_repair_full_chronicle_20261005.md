# Partner 全程修复、验证与偏差复盘

日期：2026-10-05  
性质：按本轮连续对话、真实运行证据和版本验收记录重建的总时间线  
当前结论：Partner 已从多套脚本拼接系统收敛为可恢复、可审计、能做受控实验的 Event/Flow 平台；它仍未证明能在开放任务中长期、低监督地产生持续有效的项目进展、主动学习增益和自身进化。

## 1. 为什么需要这份总记录

这段开发最容易造成误判的地方，是每一阶段都确实修好了一批问题，也都能拿出通过的测试、消息、PDF 或 benchmark；但后续扩大运行范围后，又不断发现此前“通过”的只是某一层：有时只是 Event 能跑，有时只是安全门能拒绝坏候选，有时只是冻结 fixture 上得到正效应，有时只是 QQ 和 PDF 成功交付。它们都是真实进步，却不等于用户最初想要的 Partner：收到一条目标后，能自己理解、规划、执行、根据结果决定下一轮、主动获取有用知识、发现并修复自身问题，并把全过程清楚地通过 Web、QQ 和研究报告呈现出来。

因此本文不以版本号或测试数作为主线，而按以下问题回看每一阶段：

1. 当时想解决什么；
2. 实际发现了什么；
3. 改了什么；
4. 改后真正证明了什么；
5. 后续又暴露出什么边界。

文中把“人工由 Codex/Hermes 修改 Partner”与“Partner 自主发现并修改自身”严格区分。前者占了绝大多数，不能记成 Partner 的自主进化成果。

---

## 2. 时间线

### 阶段 A：先让消息、任务和实例真正工作（2026-09-12 至 09-13）

#### 当时目标

最初关注的是最直接的产品问题：Partner 能否正确接收一条消息，是否知道消息属于哪个实例、哪个项目，能否执行并回复；01–05 是否可以并行工作；消息、阶段进展和 PDF 是否真的到达 QQ，而不是只在本地生成文件。

#### 发现的问题

- 消息接收、项目归属、实例身份和回复对象容易串线；历史合成身份甚至可能被当成 QQ 收件人。
- 长动作直接占用 Event，超时后进程树、锁和检查点不可靠。
- 模型长 thinking 会耗尽 4096 token，却没有形成最终 JSON。
- 非幂等动作在 worker 重启后不能盲目重放。
- 消息把内部 Event 状态当成用户进展；PDF 有排版、字体、引用、负号和图表来源问题。
- 五个实例并发能力受 WSL/扩展盘、CPU、内存和 9p I/O 影响，固定 worker 数会放大卡顿。

#### 实质修改

- 收敛出 `Channel → Application Job → pinned Event Flow → EventWorker → EventSummary/Evidence` 的生产路径。
- 长动作改为持久后台任务；Event 负责提交、等待、核验和恢复。
- 增加 checkpoint、锁恢复、命令时限、进程树终止和非幂等恢复门。
- 五实例容量由资源调度器动态决定，而不是固定全开。
- QQ 只在平台真实 ACK 后记成功；修复收件人绑定和长消息分段。
- 报告改为真实图计划、来源核验、正文核验、PDF 渲染和分组件 ACK。
- 为消息加入事实审查与阅读审查，避免把文件存在写成结果成立。

#### 当时效果

- 五实例通道可在线；真实消息、图和 PDF 能取得 QQ ACK。
- 02 的监督分子任务真实执行 40 个 Vina docking，生成候选、姿势和接触核验。
- 视频链能完成音频、画面分段和学习笔记。
- 当时全仓检查从约 554 项逐步增加到 711、732、754 项通过。

#### 后来暴露的边界

这些结果高度依赖人工挑选任务、人工查看报告、人工纠正错误上下文和失败路径。它证明“基础设施可运行”，没有证明 Partner 自己能选对研究问题、形成有效迭代或发现框架问题。

---

### 阶段 B：把“每轮结束后自进化”接入真实运行（2026-09-14 至 09-15）

#### 当时目标

用户希望把此前“针对接收消息问题，由人指出问题后修改”的良好体验推广成自动自进化：每个项目周期结束后，Partner 自己检查消息接收、方案设计、执行、项目推进、Event 流、报告和记忆，然后提出修复、预测效果、跑 baseline/candidate，再决定晋升或拒绝。同时希望主动学习不只在出错时触发，也可以阅读论文和 GitHub 代码，寻找 Partner 尚未采用的机制。

#### 发现的问题

- 自进化候选是什么、由哪个 Event 产生、为什么启动，缺少清楚的数据合同。
- 测试数量很多，但候选、baseline、candidate、预期和 evaluator 没有统一冻结。
- LLM 生成的测试可能跳过、引用不存在函数或没有复现原问题。
- 设计 Event 会因 JSON 截断、超时和前缀解析丢字段。
- 自进化完成一个节点并不等于完整实验、生产应用或后续保持通过。

#### 实质修改

- 建立“观察 → EvidenceBundle → Opportunity → 候选选择 → 实验请求 → baseline/candidate → 审查 → 晋升/拒绝 → 经验记录”的基本链。
- 明确 baseline 不只是测试数量，而是修复前真实行为；candidate 必须只改变冻结干预变量。
- 引入失败条件、预期效果、独立评价器、回滚和生产重放。
- 两轮项目结束后固定触发 Partner 运行后审计。
- 增加自进化、主动学习每日记录和外部人工评价记录的文档纪律。
- 修复源码上下文缺失、设计对象校验、候选 JSON 修正、快照时点和报告证据输入。

#### 当时效果

02/03 完成监督试点：项目轮、消息、PDF、经验/成长/习惯更新和自进化审计都能串起来。一个候选从 50/54 到 54/54 聚焦测试，但全仓仍有 33 个失败，因此没有应用；另一实例正确得到 `no_change`。这证明安全门可以阻止不充分候选。

#### 后来暴露的边界

测试生成和审查多次依靠 Codex 人工纠正。Partner 主要是在执行已经给定的问题，而不是自主从运行轨迹中找出最重要问题。安全拒绝有效，但“自主发现 + 自主修复”仍未成立。

---

### 阶段 C：解决 9p、477 个历史 Job 和全量扫描（2026-09-16 至 09-18）

#### 当时目标

Hermes 和 Partner 在 `/mnt/e` 的 WSL/9p 路径上很慢。调查发现 worker 或 Event 会读取数百个历史 Job JSON，external 资料索引也可能递归扫描整个挂载盘。用户要求的不只是修一个读取点，而是让所有 Event 先查索引，再读取少量具体内容。

#### 发现的问题

- 多个 worker 每轮扫描 477 个历史任务 JSON；随着历史增长，复杂度持续上升。
- external 索引维护会对 `/mnt/e` 做宽扫描，并在达到 500 条或超时后提前结束，导致 TargetDiff、PocketFlow、literature、insights 等根本未进入索引。
- 代码、文档、历史 Job、外部资料和待办队列缺少统一的“索引优先、点读详情”纪律。
- 9p 上临时替换文件存在短暂空窗，未获 lease 的 worker 可能把它误判成 Flow 损坏。

#### 实质修改

- Job 调度迁入 SQLite `JobRepository` 和 `ready_jobs`，待办发现不再遍历全部 JSON。
- 建立资源目录、代码索引和 external 分块索引；每个顶层目录可独立维护、失败可续跑。
- external 索引由约 8680 条扩到约 9875 条，纳入 TargetDiff、PocketFlow、literature、insights、实验等资料。
- 执行器禁止递归扫描整个 `partner_workspace`，只允许索引命中后点读明确路径。
- shared worker 改为先取得 DB lease，再读取 Flow，避免把 9p 替换空窗解释成损坏。
- 之后又增加过期 lease 重认领和 fencing token，避免旧 worker 继续写。

#### 当时效果

477 Job fixture 中，使用验证记忆的 arm 能直接选择 ready-job SQLite 索引并读取 0 个历史 JSON；无关经验不能得到同样结果。主动学习可以从 external 索引选到真正的分子、Agent 和论文资料。

#### 后来暴露的边界

索引解决了 I/O 和上下文选择问题，却没有自动解决“选中的内容是否有用”。索引可找到资料，Partner 仍可能只做摘要、不消费，或者把无关资料包装成学习成果。

---

### 阶段 D：从提示词式循环转向 Commitment 和 Core v1（2026-09-19 至 09-25）

#### 当时目标

用户提出一个明确的研究赌注：固定数据、模型、target-group split 和预算，只增加预声明 target-level feature，预期 RMSE 至少下降 0.03，并冻结泄漏、官方 test、时间和其他指标 guardrail。由此形成新的核心闭环：LLM 提假设和候选，潜空间模型预测未来，Jev 做类型化判断，Commitment 冻结选择，Event Runtime 执行，Settlement 按真实结果裁决。

#### 发现的问题

- 旧循环允许执行中改变目标、评价口径或成功标准。
- benchmark subject 可能看到隐藏 evaluator 信息，或 baseline/candidate 不独立。
- 重复 seed 实际不产生独立样本，却可能被当作重复实验。
- Job/Flow 的 Commitment 记录与真实执行链未真正绑定。
- 配置分散在 `agent_api_config.json`、`api.json` 和其他文件，模型真相不清楚。

#### 实质修改

- 引入不可变 Commitment、BetRecord、Settlement、abstention 和明确失败终态。
- Core v1 建立统一状态、有限候选、Jev typed adapter、本地 PCA+ridge 潜状态预测、决策记录和三类触发合同。
- benchmark 改为 Event-native：协议解析、环境预检、run freeze、两臂执行、guardrail、paired comparison、bootstrap、Settlement、报告全部是 Event。
- 隐藏 evaluator 与 subject view 分离；baseline/candidate 只允许声明的单一差异。
- `api.json` 成为主 LLM 配置；删除额外 `agent_api_config.json` 的使用路径；主模型切到用户购买的 Qwen。Jev 和未来世界模型进入单独 model service 配置。
- Event Flow 计划继续由 LLM 产生候选和语义结构，确定性 Runtime 负责边界、依赖、权限和恢复；没有用神经网络直接替代规划器。

#### 当时效果

- Core/Commitment/Event 聚焦检查 174 项通过。
- 单任务两轮闭环能够复用相同 split、执行真实 baseline/candidate、生成 Settlement、更新记忆并交付报告。
- Partner-LoopBench 开始区分 single-turn 与完整 Partner，能测记忆是否改变下一动作。

#### 后来暴露的边界

Jev 大多是 shadow；潜状态模型只积累少量内部 transition，不能视为有预测能力的世界模型。很多成功来自冻结的内部 fixture。Commitment 提高了诚实性和复算性，却不能保证 LLM 提出的候选本身有研究价值。

---

### 阶段 E：让运行“看得见”，建立 Expected Run v1/v2 与 Sprint 38（2026-09-25 至 09-27）

#### 当时目标

用户反复指出：只能听开发者说“跑通了”，但看不到发了什么消息、生成了什么 Flow、每个 Event 输入输出是什么，也看不出 PDF 在讲研究还是讲运行时。因此先手工定义预期消息日志、网页报告、PDF 和完整 Event/Flow 图，再让真实运行逐条对照。

#### 发现的问题

- Web 的产物区和 Event 时间线过于粗糙。
- QQ 只报“开始/完成”，没有原因、动作、证据、判断和下一步。
- PDF 以 Event、耗时和文件清单为主体，研究内容反而被挤到附录。
- 两轮迭代是硬编码，LLM 不真正决定是否继续。
- 报告、Web、QQ 会分别从不同中间状态推断，数字和状态可能矛盾。
- 日志中重复写入大块 `flow_outputs`，造成数十 MiB 膨胀。

#### 实质修改

- 建立 Expected Run：原始消息、Commitment、动态 Event Flow、逐 Event 输入输出、迭代决策、主动学习、自进化、benchmark、消息、Web 和 PDF 都有预期样例。
- Sprint 38 将固定两轮改成 LLM `next_decide` + 确定性 budget guard；支持 1、2、4 轮和按结果停止。
- Web 从实际 Job/Flow/Event 日志投影运行图；每个 Event 保存 input/output digest、证据和状态。
- QQ 改为里程碑消息；完整 Event 细节留在 Web。
- 报告改成研究问题、协议、结果、迭代、学习影响、边界为主体，Event Flow 放附录。
- 运行后冻结 `FinalRunState`/`RunNarrative`，消息、Web、PDF 和记忆开始共享同一事实源。
- 日志引入 digest 去重，避免跨 Event 重复保存相同大 payload。

#### 当时效果

- 一个两轮真实研究 Job 达到 14/14 效果验收，RMSE `0.7885 → 0.6495`，bootstrap CI `[0.1291, 0.1489]`，学习 handoff 被后续轮消费。
- Web、QQ 文本、QQ PDF 和自进化消息取得真实回执。
- 一次运行后自进化修复日志重复问题，完成 baseline/candidate、fresh interpreter 验证和生产生效。

#### 后来暴露的边界

唯一四轮压力样本后两轮执行失败，因此只证明动态拓扑能生成四轮，没有证明四轮科学迭代有效。那次自进化也经过外部复核后才发现首版测试未覆盖 Runner 的真实生命周期，仍属于监督下成功，不是无人监督稳定自修复。

---

### 阶段 F：清理仓库、前端和三任务独立验收（2026-09-28）

#### 当时目标

用户要求删除多余 GUI/TUI，保留 Web 与 QQ；整理 `partner/`、`partner_workspace/`、scripts、benchmark、tests、docs，删除第三方冗余和垃圾文件，并分别让实例做项目、自进化、主动学习。

#### 实质修改

- 文档按 architecture、research、operations、testing、sprints、handoff、active_learning、self_evolution、reference、archive 分类。
- scripts 和 benchmark 按职责分目录；清理缓存、旧 PID、可再生前端产物和无效备份，保留真实历史证据与登录态。
- GUI/TUI 从产品方向退出，Web 成为主要可视化入口，QQ 保留为通知和对话渠道。
- Web、QQ 和 Runtime 共用 Application Job/Read Model，不允许前端自行猜测业务状态。
- 三个独立 Bot 分别验证：日志自进化、分子 matched comparison、external 主动学习。

#### 当时效果

- 自进化能拒绝未复现原症状的红测。
- 分子任务在同一候选池、同 seed 下诚实 reject 违反 QED/SA guardrail 的 candidate。
- 主动学习从 external 索引读取三份资料，生成带哈希、quote span 和失败条件的想法，不冒充已经改善。
- QQ 文本和 PDF 获得真实平台 ACK，Web API 可查看 Job。

#### 后来暴露的边界

三个任务中，“诚实拒绝”多于“实质改善”。这提高了可靠性，却也说明 Partner 能避免部分假阳性，但还不擅长产生高质量、可执行、能改善结果的候选。

---

### 阶段 G：Hermes 更新、旧长会话退出与 v3 三链收口（2026-09-29 至 09-30）

#### 当时目标

Hermes 长会话达到约 26 万 token，理解偏差、运行慢、自动 cron 又会继续发消息。用户要求升级 Hermes、停止 cron/worker、开新会话，并由短执行契约驱动；随后只跑 01 项目、02 主动学习、03 自进化三条真实链。

#### 实质修改

- Hermes 升级并切换新会话；复杂架构使用 `qwen3.7-plus`，Flash 只执行冻结短任务。
- 限制单轮工具迭代和接口超时；禁止全仓 `find/grep`，优先索引、`rg` 和明确路径。
- 测试保留真实退出码，禁止 `| tail` 掩盖失败。
- v3 明确三种根 Flow：`project_research_cycle`、`learning_improvement_cycle`、`self_improvement_cycle`。
- 01 完成真实 DAVIS benchmark；02 读取未读本地来源并做证据就绪度 matched comparison；03 从真实日志发现时间戳缺陷，完成红—绿、fresh process、独立评价器和生产应用。
- 02/03 也获得浅绿色 HTML、中文 PDF、Flow 图、manifest 和 QQ ACK。

#### 当时效果

- 01：RMSE `0.790061 → 0.686193`，effect `0.103868`，1000 次 bootstrap，硬 guardrail 全通过。
- 02：来源绑定使证据就绪度 accuracy `0.60 → 1.00`，effect `0.40`。结论只限于证据判断，不外推科研能力。
- 03：修复 Job 时间戳生命周期缺陷，生产重放通过。
- 最终全仓为 1500 passed、4 skipped。

#### 后来暴露的边界

v3 的项目、学习和自进化各只有少量专门设计案例。03 的成功问题属于已观察到的内部缺陷；02 的效果是人工构造的五个 evidence-readiness case，而不是真实项目提升。它证明三条链可分别闭合，仍未证明长期混合运行。

---

### 阶段 H：v4.0–v4.3——从单次闭环扩展到纵向、跨域和保持（2026-09-30 至 10-03）

#### 当时目标

v4 不再满足于“跑过一次”，开始测多 Episode、正负控、学习跨轮消费、自进化 repair@1、错误晋升、长间隔记忆和留出泛化。

#### 实质修改

- 建立 Suite → Episode → Arm 的 Event benchmark 层。
- 项目、主动学习、自进化都使用冻结对照和预注册负控。
- 主动学习使用 A/B/C 三臂：不读、读但屏蔽、读并真实消费，以分离“看过资料”和“资料改变行动”。
- 自进化增加自然历史缺陷、干净负例、隔离 replay、生产源码哈希和 false-promotion 指标。
- v4.2 扩到 DAVIS、年龄预测、肺分割、MOG 等跨域任务；增加语义来源综合和长间隔 memory 消费。
- v4.3 使用开发期未见的来源和缺陷，测试 lag 5/10/19、10/25/49 的记忆保持；增加人类双标包，但不伪造人工完成。
- 运行中修复 QQ allow-list、子 Episode 失败却父 Job completed、shared worker read-before-claim、过期 lease 接管、专用 benchmark 消息被通用 critic 拦截等机制问题。

#### 当时效果

- v4 M7：6/6 Episode 完成；项目 RMSE 改善 `0.103868`；形成 source→memory→action→effect 链；自进化正例通过、干净负例正确 reject。
- v4.1：三个 Suite 共 21/21 Episode，15 confirmed、6 个预注册负控 rejected，false-promotion=0。
- v4.2：两套共 24/24 Episode，主动学习三臂 C−B 均值 0.75；跨域项目获得非零效果；三类自进化缺陷 repair@1=1。
- v4.3：留出年龄候选使 matched utility effect=0.36184；typed memory 在最长 49 Episode 后仍被消费；两个留出运行缺陷 replay 通过。

#### 后来暴露的边界

这些 Suite 很强地证明了协议、隔离、记忆读取和已定义 evaluator 的能力，但任务仍来自预构造矩阵，学习来源多是本地冻结的精确事实，隐藏答案和 evaluator 由开发者设计。它还没有证明 Partner 能在开放科研中自己发现值得学什么、把复杂文献综合成新假设，并在真正未知任务上获益。

---

### 阶段 I：v5——开放泛化研究层和论文级门（2026-10-04）

#### 当时目标

围绕可能的 Nature 论文，不只展示系统功能，而提出可检验的总体假设：知识消费是否跨项目带来净收益，记忆是否经干扰仍保持，自进化收益扣除错误晋升后是否为正，成本与效果是否可审计。

#### 实质修改

- 增加 19 节点 `v5_research_study`。
- 冻结 H1–H4、20 条跨四领域来源、30 条历史运行失败和八臂消融。
- 两次 Qwen 选择分别看不到/看到来源，均看不到评价指标；执行后才揭示 evaluator。
- 机器 Settlement 与论文级 Settlement 分离。
- 生成 Web/PDF、复现包和人类双盲标注包。

#### 当时效果

四项目成功率 0.75，归一化 matched gain 均值 0.3898，bootstrap 95% CI `[0.0722, 0.7075]`，负迁移率 0；机器 Settlement 12 项通过。状态正确保持为 `machine_complete_external_validation_pending`，因为两名真人盲标、跨机器和跨日期证据尚未完成。

#### 后来暴露的边界

v5 是一套研究 benchmark，不等于日常 Partner。它能在封闭语料、固定候选和预注册 evaluator 上测因果作用，却不能替代真实三小时开放任务。Jev 仍是未执行 shadow；世界模型只做方向预测，不影响行动。

---

### 阶段 J：第一次五实例三小时真实长跑——流程成功、效果失败（2026-10-04）

#### 当时目标

让 01–05 不按固定轮数，而根据消息自行持续运行三小时：项目推进、benchmark、困难数据分析、主动学习和 Partner 自进化各负责一项。用户特别担心无意义重复、没有真实迭代、主动学习没有用，以及消息/PDF看不出做了什么。

#### 真实结果

五个 Job 共执行 80 个项目轮：

| 实例 | 项目轮 | execute 成功/失败 | 有效项目产物 | 主动学习 Flow | 终态 |
|---|---:|---:|---:|---:|---|
| 01 | 21 | 3/18 | 0 | 0 | completed |
| 02 | 17 | 5/11，另 1 轮前置失败 | benchmark 边界元数据 | 0 | failed |
| 03 | 14 | 3/11 | 轨迹格式诊断 | 0 | failed |
| 04 | 12 | 3/9 | 0 | 0 | failed |
| 05 | 16 | 0/16 | 0 | 0 | failed |

本地账本记录 2160 次 Qwen 调用、约 2542 万 token，其中 action 占调用 76.8%、token 79.2%。问题并非简单的“调用太少”，而是调用位置错误：大量 token 用于反复让模型把文本转换成 shell 命令；用于候选比较、来源深读、跨轮综合和代码定位的调用过少。

#### 发现的根因

1. 中文句号污染 Job ID 解析，当前 Job 自己的路径被当作 foreign，动作被重复拒绝。
2. `execution_contract.json` 等运行审计文件被误算成业务产物，产生假 `business_delta`。
3. deadline 被解释成“必须持续开新轮”，同一失败只换措辞就能继续。
4. 04 被送入普通项目 Flow，主动学习次数为 0；最终 QQ 却错误声称完成学习。
5. 02 benchmark 缺 CP4–CP6、指标为空，虽正确 fail-closed，但未真正执行完成。
6. 自进化审计选了日志膨胀，没优先处理阻塞所有项目动作的路径解析错误。
7. 02–05 的 QQ `.sent` 已有 HTTP 200，但父 Flow 因 ACK 竞态标记失败。
8. 多个 Job 超出三小时 16–43 分钟，收尾没有硬截止。
9. PDF 把 elapsed time、Event index 和 checkpoint 当核心图，无法说明研究结果。

#### 修复

- 精确 Job ID 解析；运行审计文件不再计业务进展。
- 相同机制失败两次熔断；低信息和重复动作停止。
- 显式主动学习任务冻结 `require_once`。
- 增加 `round_evidence_table.json` 和 `learning_summary.json`。
- 自进化审计覆盖动态轮次，并按严重度/因果优先级选择问题。
- benchmark 必须同时有确定性 decision 和数值 effect 才能称有效。
- 报告禁止用运维字段冒充领域图；无领域结果时生成阻塞诊断。
- ACK 等待窗口扩大并保持有界。

#### 改后仍缺什么

这些修改先通过静态和受控回归；当时尚无新的三小时运行，所以不能宣称长跑效果修好。

---

### 阶段 K：效果型重构——让蓝图控制执行、让三轨共享事实（2026-10-04）

#### 目标

针对三小时失败，把问题从“再加 prompt”提升为架构修复：动态计划必须真正控制 Event 子图；主动学习必须按内容选择 evaluator；自进化候选必须与真实源码和测试一致；最终消息、Web、PDF 和记忆必须消费同一事实。

#### 实质修改

- `project_cycle_round@3.2` 先解析输入，再由 proposer/critic 选择实际 Event 子图；Runtime 将未选节点标为 skipped，并记录 planned/actual sequence 与哈希。
- 子 Flow 失败形成规范化失败签名；第一次作为负证据，连续失败转自修复。
- 主动学习不再共享固定 readiness fixture；增加原子写、RRF、冲突检测等内容相关 evaluator，无适配器时 abstain。
- 自进化增加 target-consistency gate：测试必须通过模块、导入或符号与目标源码相连。
- `meta_cycle` 分开项目、主动学习、自进化子轨，再由根 Flow 汇总。
- 审计、自进化之后冻结 `FinalRunState`，各前端只渲染该版本。
- 标准消息减少到语义里程碑；复杂规划/critic 使用 `qwen3.7-plus`，短执行使用 Flash。

#### 验证

真实 DAVIS 30,056 行预检通过；新增效果合同 10 项和聚焦组合 81 项通过；全仓首轮 1561 passed、3 failed、4 skipped，三项修复后的相关集合 60 passed。

#### 边界

它修复了“设计 Flow 但实际固定全跑”的结构错误，却仍需要开放任务证明 LLM 能设计出有价值的子图，而不只是合法子图。

---

### 阶段 L：五实例十分钟 canary——再次暴露“组件真相丢失”和“自进化空转”（2026-10-04 至 10-05）

#### 真实结果

- 01：约 1042 秒后取消，53 个业务 Event、4 个 Flow、9 条 QQ；形成评分 baseline 和第二样本，但主动学习失败，无 PDF。
- 02：约 1025 秒后取消，110 个 Event、7 个 Flow、7 条 QQ；真实 benchmark 成功：RMSE `0.789588 → 0.682682`，effect `0.106906`，95% CI `[0.098958, 0.115062]`，全部硬 guardrail 通过；父结果和报告没有及时呈现。
- 03：约 851 秒后取消；形成数据可用性报告和脚本，却没有用户要求的窗口敏感性数值/图，然后进入自进化。
- 04：322 秒完成；读取 2 个来源、形成 3 个想法，但首要想法缺 evaluator，effect=0；PDF 和 QQ 实际成功。
- 05：561 秒完成；重复自主进化 7 次，最终 inconclusive，没有真实 source target、baseline/candidate；PDF 和 QQ 实际成功。

#### 新发现的问题

1. 必做 benchmark 排在开放研究之后，容易被 deadline 挤到末尾。
2. 十分钟只留 60 秒收尾，不足以完成 Settlement、消息、PDF 和 ACK。
3. worker 从 5 缩到 3 时会释放 lease，却不把仍有 ready Event 的 running Job放回队列。
4. LLM 可在没有逐条满足原始 success criteria 时宣布 objective complete。
5. 自进化把“读过文件”当成“发现问题”；随机 opportunity ID 又让同一泛化问题显得新颖。
6. 新异常进入实验时被硬编码映射为旧“时间戳问题”。
7. Web 只读 project round 文件，丢失真实成功的 benchmark child 结果。
8. acceptance 只认项目 Flow 的 `report.json/report_ack.json`，误判独立学习/自进化 PDF 未生成。
9. 独立报告 HTML 有 SVG，但 PDF 没嵌图。
10. 消息计数只看 lifecycle compose，漏掉专用结算消息和 PDF 附件。
11. 子 benchmark 成功与根 Job 完成被混成单一状态。

#### 2026-10-05 完成的修复

- `project_cycle 3.3`、`project_research_cycle 1.2` 改为 benchmark-first，并保留旧版本恢复。
- 短任务收尾预算自动提高到最多约时长一半/300 秒；消息 compose/critic 分别限时 60/45 秒。
- Event timeout 受 Job 绝对截止约束；截止后不再启动新 Event。
- worker 在安全边界释放时，将 running + ready 的 Job重新 schedule。
- `next_decide` 必须逐条输出 `success_criteria_assessment`；guard 要求证据命中当前轮 verified refs。
- 健康 probe 返回零候选；自进化用稳定目标签名判重，无新目标立即停止。
- 新增五类结构化异常：待办索引丢失、硬截止越界、重复空自进化、子 benchmark 未进入父终态、必需报告缺失。
- 不同异常映射不同源码目标、reproducer 和独立评价器，不再全部套时间戳模板。
- 主动学习新增文本到实验 schema、候选空间剪枝和多轨迹共识 evaluator。
- Web 投影 `benchmark.aggregate/settlement`；同时保留 component result 和 root completion。
- acceptance 读取独立改进 Flow 的 manifest、消息 ACK、PDF ACK 和 SHA-256。
- 报告 Event 从同一 `flow_graph.json` 生成浅绿色 PNG 并嵌入 PDF。
- 项目长周期与独立学习/自进化使用不同的合理消息密度门。

#### 验证

- 核心闭环定向检查 108 项通过。
- 自进化、索引和新增效果检查 62 项通过。
- 新增深层修复测试覆盖健康日志零候选、内容相关学习 adapter、成功条件证据门、benchmark-first 版本恢复、PDF 嵌图、重复自进化异常定位。
- 全仓运行到 1467 passed、1 skipped 后，为取得两个极慢失败详情中止；两个失败都是旧版本/兼容断言，修复后相关测试通过。
- 历史结果重新投影后，02 的真实 benchmark 数字可见；04/05 的 Web/QQ/PDF 交付被正确识别。旧 PDF 仍无图，新的生成路径才会嵌图。

#### 当前边界

新代码尚未重新执行一个完整的十分钟真实 canary。因此现阶段只能说根因修复和回归通过，不能说实际运行效果已经达到预期。

---

## 3. 一路改到底，Partner 获得了哪些实质能力

### 3.1 运行时与调度

- 单一 Application Job 和版本固定的 Event Flow。
- Event 级持久化、幂等、恢复、超时、权限、证据和哈希。
- SQLite 待办索引、lease、fencing token、过期接管和缩容重新入队。
- 旧 Flow 版本可寻址，避免更新后在途 Job 静默换图。
- 动态资源容量和有界截止；当前又加入 Job 级硬 deadline。

这部分已从“脚本能跑”提升到有明确一致性合同的运行平台。

### 3.2 Event/Flow 架构

- 项目推进、主动学习、自进化、benchmark、消息、报告、记忆都被表达为 Event。
- Flow 是 Event 的可恢复依赖图；LLM 可以提出候选子图，critic 冻结，Runtime 物化和执行。
- 子 Flow 有明确父子关系、记录、恢复和结果归集。
- meta cycle 能协调三条工作流，而不是把所有目标塞进一个通用循环。

这是 Partner 目前最稳固、也最有论文辨识度的工程贡献之一。

### 3.3 科学与决策可靠性

- Commitment 冻结问题、候选、预期、预算、失败条件和 evaluator。
- baseline/candidate、相同 split、单变量差异、bootstrap、guardrail 和 Settlement 已形成统一协议。
- abstention、falsified、rejected、inconclusive、no_change 成为合法结果。
- 原始 success criteria 现在必须逐条绑定验证证据。
- 项目结果、主动学习效果和 Partner 自进化不再用同一个“改善”字段混在一起。

Partner 比早期更不容易把流程完成或文件存在冒充科研成功。

### 3.4 主动学习

- external 资料有资源索引、哈希、quote span、来源状态和已读/未读选择。
- 能生成 source-bound claim、边界、反例、迁移假设和失败条件。
- 能用 A/B/C 臂分离“没读、读了但没消费、读且消费”。
- 有若干确定性内容相关 evaluator；无 evaluator 时能 abstain。
- 记忆可以跨多个 Episode 被引用并在冻结 fixture 上测得 effect。

它已不再只是“搜索并摘要”，但真正开放的文献综合与项目收益仍弱。

### 3.5 自进化

- 从真实日志建立 EvidenceBundle 和结构化 anomaly。
- Opportunity、目标源码、reproducer、baseline/candidate、测试审查、隔离运行、fresh-process replay、生产晋升和回滚都有状态。
- target-consistency 防止测试与目标源码无关。
- false promotion、repair@1、生产生效和干净负例可以独立统计。
- 新修复使健康日志不再制造候选，同一问题不能靠随机 ID 重跑；五类运行时异常可以确定性发现并映射到不同目标。

它已经具备安全的“候选实验平台”，但自主发现未知问题的能力仍有限。

### 3.6 可观察性与产品输出

- Web 可查看 Job、Flow、Event、输入输出摘要、证据、图和 acceptance。
- QQ 有开始、关键决策、结算、报告等里程碑，并以真实 ACK 作为交付证据。
- PDF/HTML/Markdown/机器 JSON 开始共享 FinalRunState/RunNarrative。
- 报告以研究内容为主，运行图放附录；禁止拿耗时、Event index 当研究图。
- benchmark/expected run 自身也成为 Partner 的特色资产，而不只是传统单元测试。

### 3.7 benchmark 研究层

- 从单任务 frozen benchmark 扩展到三链 benchmark、纵向 Episode、跨域 Suite、留出与记忆保持、v5 Study。
- 有正负控、盲化、hidden evaluator、成本记录、错误晋升、复现包和外部验证门。
- 能区分机器完成与论文级完成。

这套研究框架已相当丰富，但它测得更多是“受控协议下的能力”，还未等价于日常开放自治。

---

## 4. 为什么做了这么多，仍与预期有很大差距

### 4.1 修复的大部分工作是外部开发者完成的

Codex、Hermes和用户不断阅读日志、指出根因、设计 Event、补 evaluator、修代码和写测试。Partner 偶尔完成生产自进化，但多数关键进步不是它自己发现的。系统的“自进化基础设施”很强，真正自主发现与修复的成功率证据很少。

### 4.2 “会闭环”长期被误当成“闭环有效”

Event 全完成、Job completed、QQ 发出、PDF 生成、测试通过，都只是运行正确性。三小时运行用 80 个项目轮清楚证明：一个系统可以非常忙、日志很多、模型调用很多，却几乎没有业务产物。直到 Expected Effect v4 才把“真实项目增量、知识增量、自身改进”放在完成标志之上。

### 4.3 benchmark 与真实任务之间仍有明显分布差

v3–v5 的许多正结果来自冻结数据、固定候选、预构造 evaluator 和明确正负控。真实开放任务里，Partner 必须自己提出候选、找到可执行路径、处理工具失败、选择评价指标；这正是三小时运行失败最严重的部分。

### 4.4 LLM 的调用结构仍不理想

不是简单增加 token 就能解决。三小时运行已经消耗约 2542 万 token，但近八成花在 action 转 shell 的重复尝试。需要更多的是在正确位置使用模型：候选空间形成、反方审查、跨轮证据综合、知识缺口判断、因果诊断和停止决策；执行格式修复应由类型化工具解决。

### 4.5 计划的可执行性和工具能力仍脱节

LLM 能写出看似合理的研究计划，但不一定知道当前数据、依赖、格式、算力和工具能否支持。03 知道 `.nc` 不可读后，没有及时切换到 PDB/PRMTOP 静态路线；这说明“认识到阻塞”和“选择可行替代实验”之间仍缺能力模型和强制 fallback search。

### 4.6 主动学习的瓶颈已从“找到资料”转为“形成可验证干预”

索引、深读、引文和 handoff 已经可做。真正困难的是：学到的机制如何改变下一项目动作，以及如何在相同预算下证明改变有效。当前 evaluator 仍是有限手写适配器；没有适配器时诚实 abstain 是对的，但也意味着大量新知识无法进入效果闭环。

### 4.7 自进化的问题发现仍依赖预编码异常

最新五类 anomaly 能覆盖这次已知事故，但“能检测已编码问题”不等于“能发现未知机制缺陷”。真正需要的是更通用的 invariant、因果异常检测、跨 Job 聚类和源码行为模型，然后再让 LLM解释；否则每次仍是人先发现问题，再把它写成 Partner 会发现的问题。

### 4.8 长期运行把小误差放大成结构性空转

一次错误路由、路径解析或 `business_delta` 假阳性，在单轮中只是一个 bug；在 deadline 循环中会生成十几轮重复动作、数百次模型调用和大量误导消息。长期自治首先需要强停止规则、失败签名、动作身份和信息增益，而不是先增加运行时长。

### 4.9 统一事实模型直到后期才真正建立

早期消息、Web、PDF、acceptance 各自猜测事实，所以出现“benchmark 成功但网页为空”“主动学习没运行但 QQ 说完成”“PDF 已发送但验收说缺失”。FinalRunState/RunNarrative 和 component/root 双层状态已经修复大部分结构问题，但新路径还缺真实 canary 证明。

### 4.10 前端和报告改善了可见性，却不能替代能力

浅绿色 Web、PDF、Flow 图和消息模板可以让问题更容易看见，但不会让研究自动变好。反过来，如果报告漂亮而底层没有真实产物，用户会更容易被误导。现在报告已增加事实门，仍需要通过真实运行反复校准内容重心。

### 4.11 测试规模大，但效果测试仍不够开放

测试数从数百增长到一千五百以上，主要保障兼容性、恢复、安全、格式和固定协议。它们很有价值，却不能衡量开放任务中的假设质量、替代路线能力、文献综合价值和未知缺陷召回。v5 开始补这层，但真人标注、跨机器、跨日期和开放任务仍未完成。

### 4.12 系统复杂度本身已经成为风险

版本化 Flow、子 Flow、运行时、索引、消息、报告、benchmark、记忆和多实例彼此耦合。每增加一层，也增加状态传播、历史兼容、父子归集和时间预算的失败面。Partner 需要进一步减少并统一核心抽象，而不是继续增加旁路和专用模板。

---

## 5. 对当前成熟度的准确判断

| 能力 | 当前判断 | 依据 |
|---|---|---|
| 消息接收、Job 入队、QQ/Web 交付 | 较成熟 | 多次真实 ACK、统一 Application Job、当前有回执与哈希 |
| Event/Flow 执行、恢复、索引 | 较成熟但仍需压力验证 | 版本化 Flow、lease/fencing、ready 索引、9p 修复 |
| 冻结 benchmark 与确定性 Settlement | 成熟于已有协议 | DAVIS 多次真实 baseline/candidate 和 guardrail |
| 动态项目迭代 | 部分成熟 | 能动态生成轮次和停止；长跑仍出现空转和替代路线不足 |
| 主动学习资料处理 | 部分成熟 | 能索引、深读、引用、handoff；开放下游收益不足 |
| 自进化实验安全链 | 较成熟 | 红绿、隔离、fresh replay、回滚、拒绝门均有证据 |
| 自主发现未知 Partner 缺陷 | 较弱 | 主要成功来自人工指出或预编码 anomaly |
| 长期无人监督项目推进 | 未证明 | 三小时五实例效果失败 |
| 长期主动学习与项目增益 | 未证明 | 三小时主动学习为 0；受控 Suite 不等于开放运行 |
| 长期自主自进化 | 未证明 | 重复空候选、问题优先级错误，最新修复尚未实跑 |
| Web/QQ/PDF 同一事实 | 结构已补齐，待复验 | 历史已纠正投影；新链尚无 post-fix canary |
| 论文级一般性主张 | 未达到 | 缺真人双标、跨机器/日期和足量独立开放任务 |

---

## 6. 当前最重要的下一步

下一步不应再直接跑五实例三小时，也不应继续增加大版本。先运行一个十分钟、单实例、带 benchmark 的真实 canary，严格检查：

1. benchmark 是否先执行并产生可复算结果；
2. 项目轮是否在收尾窗口前停止开启新工作；
3. LLM 是否根据累计证据选择不同而可执行的下一动作；
4. 原始成功条件是否逐条由当前证据满足；
5. 主动学习若触发，是否产生来源、handoff、消费和两级效果状态；
6. 自进化是否只对结构化可复现 anomaly 建候选，并定位正确源码；
7. 根 Job 与子实验结果是否分别保存；
8. Web、QQ、PDF、acceptance 是否显示相同事实和哈希；
9. 十分钟硬截止是否真实生效；
10. 最终报告是否让不了解 Event 架构的研究者看懂实际研究结果和限制。

只有这个 canary 通过，才扩到 02 主动学习、03 自进化两个定向任务；三项都通过后，再做五实例 20–30 分钟并发；最后才值得恢复三小时长跑。

---

## 7. 最终总结

这一路最实质的成果，是把 Partner 从“多个脚本、多个入口、多个状态文件拼出来的 Agent”改造成了一个以 Event/Flow、Commitment、Settlement、索引、证据和版本恢复为核心的研究代理运行平台。它能做真实执行、确定性对照、诚实拒绝、来源绑定学习、受控自进化、跨轮记忆和多渠道报告；并且开始拥有一套可以写成论文方法部分的 benchmark 与审计语言。

距离预期仍然大，是因为预期的核心不是平台，而是平台上的自主认知效果：Partner 要自己找到值得做的问题、提出可执行且有信息增益的实验、在失败后切换路线、学习真正有用的知识、发现未知的自身缺陷，并长期保持这些能力。现有系统最强的是编排、证据、安全门和受控 benchmark；最弱的是开放候选质量、能力感知规划、未知问题发现和长期效果。过去很多阶段优化了“如何可靠地做一件事”，下一阶段必须集中证明“它自己选择做的事值得做，而且结果真的改变了下一步”。

## 8. 主要证据入口

- [当前状态](../current_status.md)
- [三小时 Expected Effect v4](five_instance_three_hour_expected_effect_v4_20261004.md)
- [三小时真实结果](five_instance_three_hour_results_20261004.md)
- [三小时效果审计](five_instance_three_hour_effect_audit_20261004.md)
- [三小时失败修复](five_instance_three_hour_remediation_20261004.md)

## 2026-10-05：修复后五实例三小时效果复验

修复后的再次长测没有通过。五个 Job 都在三小时 deadline 前终结：01/02/03 分别运行约 57、107、31 分钟，04 在主动学习来源对照阶段失败，05 在 deadline 尚余近三小时时以 `no_candidate` 结束。02 的冻结 benchmark 真实有效，但主动学习和自进化没有形成效果；03 出现代理指标被叙事扩张为稳定性结论；01 的评分样本混入非论文文件。

运行中还发现显式 improvement mode 曾依赖 `scope=partner` 才进入专用 Flow，已在 `partner/application/service.py` 修复并增加回归。完整证据、逐实例分析和后续修复顺序见 [五实例三小时效果复验](five_instance_three_hour_effect_retest_20261005.md)。
- [效果型闭环重构](effect_bearing_loop_refactor_20261004.md)
- [十分钟深层审计与修复](five_instance_ten_min_effect_deep_audit_and_repairs_20261004.md)
- [v3 三实例验收](v3_three_instance_acceptance_20260930.md)
- [v4.1 多样例验收](v4_1_real_expansion_acceptance_20260930.md)
- [v4.2 跨域与长时记忆](v4_2_cross_domain_long_horizon_acceptance_20260930.md)
- [v4.3 留出泛化与保持](v4_3_generalization_retention_acceptance_20261003.md)
- [v5 机器 pilot](v5_machine_pilot_acceptance_20261004.md)
