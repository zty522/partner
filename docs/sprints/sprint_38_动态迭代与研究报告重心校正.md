# Sprint 38：动态迭代、真实 Flow 投影与研究报告重心校正

状态：Implemented / architecture accepted；Expected Run v2 条件验收  
日期：2026-09-27

## 一句话目标

把当前“最多三轮的预展开项目周期、固定两次自进化尝试、运行过程占据报告主体”改为：**LLM 依据每轮真实 Settlement 判断是否继续，确定性预算与证据门负责约束；网页和 PDF 以具体研究问题、方法、结果与边界为主体，Event/Flow 作为独立可追溯层；本次运行图由真实日志自动生成。**

## 已确认的现状

1. `project_cycle` 在 Flow 定义中预先展开第一至第三轮；LLM 能决定是否进入下一槽位，但不能生成任意数量的后续轮。
2. `cycle.initialize` 把 `max_rounds` 强制夹在 1–3；这是安全上限，同时也是当前结构上限。
3. `autonomous_evolution` 用 `for attempt in (1, 2)` 固定两个候选尝试。
4. `web.run_trace` 已能读取 Flow 计划、Event 状态和依赖，但尚无统一的运行图投影、渲染与核验 Event。
5. PDF 提示词已经要求研究内容优先，但 `run_summary_collect` 同时产出结果总结与运行总结，来源没有角色分层；人工预期样稿也错误地把运行过程放在主体位置。

## 核心设计决定

### 1. 轮次不是 Flow 拓扑常量

父 Flow 只保留一个循环控制器。每次迭代动态创建一个版本化 `project_iteration` 子 Flow：

```text
cycle.initialize
→ iteration.context_build
→ iteration.flow_design          # LLM 设计当前轮 Event 蓝图
→ iteration.design_critic        # 结构、可执行性、非重复性审查
→ commitment.freeze
→ project_iteration child Flow
→ iteration.settlement
→ iteration.next_decide          # LLM：continue / learn_then_continue / complete / stop
→ iteration.budget_guard         # 确定性否决门
→ loop or final_assess
```

`iteration.next_decide` 必须输出：

- `decision`
- `objective_complete`
- `remaining_gap`
- `next_hypothesis`
- `why_not_repeat`
- `expected_information_gain`
- `required_evidence`
- `stop_reason`

LLM 负责判断研究价值和下一步；程序负责预算、重复、证据、风险与用户协议。不得仅因模型输出 `continue` 就无限运行。

### 2. 预算是上限，不是计划轮数

默认安全边界：

- 项目最多 5 轮，可由用户显式缩小或放宽；
- 连续 2 轮没有新的可核验信息时停止；
- 同一知识缺口最多触发 1 次未产生新来源的主动学习；
- 每轮冻结模型调用、动作、墙钟和成本预算；
- 已完成目标、没有新假设、重复已否证动作、不可解决阻塞或预算耗尽时停止。

最终记录必须说明实际停止原因。报告不得把预算上限写成“计划执行轮数”。

### 3. 自进化候选同样动态

删除固定 `for attempt in (1, 2)`。每次 Candidate 经过：

```text
issue.freeze → tests.freeze → baseline → candidate → compare → analyze
→ evolution.next_decide → evolution.budget_guard → next attempt / reject / promote
```

下一次尝试必须有新的、可区分的修复假设；只改措辞、重复补丁或重复同一失败测试不能继续消耗预算。

### 4. 真实运行图是确定性投影

新增 Events：

- `presentation.flow_graph_project`：从本 Job 的 `flow_plan`、Event 日志和 Flow 终态生成 `graph.json`；
- `visualization.flow_graph_render`：把 `graph.json` 渲染为 SVG/PNG；
- `visualization.flow_graph_verify`：核对节点、依赖、状态、轮次和日志一致性。

LLM 只可生成短标签。拓扑、状态、次数和依赖必须来自真实日志。网页实时读取同一 `graph.json`；PDF 只嵌入最终冻结图。

### 5. 研究报告和运行审计分层

网页默认页是研究报告：

1. 研究问题与核心结论；
2. 数据、模型与冻结协议；
3. 每轮科学假设、唯一变化与结果；
4. 关键研究图表与统计不确定性；
5. 主动学习学到什么、如何被后续实验消费；
6. 负结果、局限和下一步研究问题。

独立标签承载：Event/Flow、消息、产物、渠道回执和 Partner 自进化。

PDF 正文至少 80% 为研究内容；Event/Flow、哈希、ACK、内部状态和自进化过程只进入短附录。完整运行审计保留为网页视图和机器 JSON，不挤占科研叙事。

### 6. 报告来源按角色隔离

`presentation.report_sources_collect` 为来源标注：

- `research_primary`
- `research_method`
- `research_result`
- `learning_source`
- `operational_trace`
- `delivery_receipt`
- `self_evolution`

LLM 正文上下文默认只接收前四类。后三类只供附录生成器和主张核验器使用，避免运行日志污染研究叙事。

## 需要修改的代码面

1. `partner/event_flows/cycle.py`
   - 用循环控制器替代第一至第三轮的静态展开；
   - 删除固定两次自进化候选展开。
2. `partner/events/cycle.py`
   - 新增类型化 `iteration.next_decide` 和确定性 `iteration.budget_guard`；
   - 轮次状态使用数字键/列表，不再依赖 `one/two/three`。
3. `partner/event_fabric/runner.py` 与子 Flow 调度层
   - 支持同一控制节点在新 iteration identity 下恢复性地产生下一子 Flow；
   - 保证幂等、崩溃恢复和重复信号不重复创建轮次。
4. `partner/events/presentation.py`
   - 来源角色分层；
   - 研究正文与运行附录分别生成；
   - 运行总结不得进入正文提示词。
5. `partner/events/figure_assets.py`、`partner/presentation/figures.py`
   - 增加 Flow graph 投影、SVG/PNG 渲染与一致性核验。
6. `partner/web/run_trace.py` 与 Web 前端
   - 默认研究报告；
   - 单独提供实验迭代、Event/Flow、产物证据、自进化、消息回执标签；
   - 运行中增量更新真实图，终态冻结。

## 验收场景

### A. 动态项目迭代

- 一个任务在第 1 轮即达标，实际只产生 1 个 iteration；
- 一个任务由 LLM 和证据门决定运行 4 轮，Flow 中真实出现 4 个 iteration；
- 第 2 轮重复旧假设时被 `budget_guard` 拒绝，不生成第 3 轮；
- 到达预算上限时诚实 `budget_exhausted`，不伪称目标完成。

### B. 主动学习插入

- Settlement 识别可由外部证据解决的知识缺口；
- 学习 Flow 返回有来源的 handoff；
- 下一项目轮显式消费 handoff；
- matched comparison 分离“学习后改变”与“学习导致改善”。

### C. 动态自进化

- 无 Partner 机制问题时零次候选并记录 `no_issue`；
- Attempt 1 失败但形成新修复假设时允许 Attempt 2；
- 没有新假设或重复补丁时停止；
- 通过隔离比较仍须 release/apply/reload/production verify 才能晋升。

### D. 报告与可观察性

- 网页首屏不出现 Event 数、哈希或渠道 ACK 作为主要结论；
- PDF 正文研究内容占比不少于 80%；
- Event/Flow 图节点数、轮次数和状态与日志逐项一致；
- PDF 图与网页图来自同一 `graph.json`；
- 研究结果失败时仍生成有价值的负结果报告，不用流程完成冒充研究成功。
- Web 发起的双渠道任务在网页和已验证 QQ 会话收到同一审查消息；QQ 以平台 ACK 而非队列文件作为成功。

## 交付物

- 动态循环实现与状态迁移测试；
- `flow_graph.schema.json`；
- 三个运行图 Events；
- Web 研究报告/审计分层界面；
- 研究优先 PDF 模板；
- 一轮、四轮、预算停止、主动学习插入、自进化零/多尝试的固定回放；
- 真实项目端到端验收报告。

## 当前 Sprint 完成条件

只有下列条件全部满足才可把 Sprint 38 标为 Accepted：

1. 轮次数来自真实 Settlement 决策，代码不存在固定 `round_one/round_two/round_three` 主链；
2. 自进化候选次数不再固定为两次；
3. 网页和 PDF 的 Flow 图均由真实运行数据生成并通过一致性核验；
4. 网页默认视图与 PDF 正文以研究内容为主；
5. 至少完成一次真实四轮项目和一次一轮即停止项目，证明轮次是动态结果；
6. 所有停止、失败、预算耗尽和未证实结论均如实展示。

## 2026-09-27 实现与验收结算

上述六项 Sprint 条件已经完成。`project_cycle@3.0.0` 使用可重复 owner 动态创建项目轮，`autonomous_evolution@3.0.0` 使用相同机制动态创建候选尝试；真实运行已出现 1、2、4 轮。运行图三个 Event、报告来源角色隔离、Web 六分区和研究优先 PDF 已投入实际运行。

最终两轮研究 Job `job_92993e22d7954de8` 的确定性效果验收为 14/14、100 分；当前报告再发行 Job `job_7b2b4f8ccdf041c7` 生成 4 页科研报告并完成交付 Flow。四轮压力 Job 确实产生四轮，但后两轮执行失败，所以只能证明动态拓扑，不能证明 v2 示例的四轮科学结果成功。完整逐条比对、负例和剩余边界见 [Sprint 38 / Expected Run v2 验收](../../benchmark/studies/reference_docs/results/sprint38_v2_acceptance_20260927.md)。
