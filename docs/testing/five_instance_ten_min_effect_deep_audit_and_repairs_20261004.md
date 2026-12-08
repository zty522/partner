# 五实例十分钟效果验收：深层问题、根因与修复

日期：2026-10-04  
证据目录：`partner_workspace/state/acceptance/five_instance_ten_min_effect_20261004_231723/`

## 结论

本轮证明了 Event Runtime、五个 QQ Bot、确定性 benchmark、独立主动学习/自进化报告可以真实运行，但没有证明 Partner 已具备稳定的长期自主推进能力。主要偏差不是单一 bug，而是“业务执行、运行时终态、用户叙事、验收投影”四层没有共享同一个事实模型。结果是：某些实验已经取得有效数值，父 Job 和报告却没有呈现；某些 Flow 完成了大量 Event，却没有形成项目增量；自进化把健康日志或一般性描述当成缺陷，产生重复候选。

## 逐项问题、根因和修复

### 1. 必做 benchmark 排在开放式研究之后

- 现象：02 先运行项目迭代，接近截止时才启动 benchmark。benchmark 实际得到 baseline RMSE 0.789588、candidate 0.682682、改善 0.106906、95% CI [0.098958, 0.115062]，硬 guardrail 全通过，但父 Job 来不及完成报告与终态。
- 根因：`project_cycle 3.2` 的依赖是 `iterate → benchmark`。
- 修复：`project_cycle 3.3` 和 `project_research_cycle 1.2` 改为 `initialize → benchmark → benchmark_settle → iterate`；保留旧版本供在途 Job 恢复。
- 验收：带 benchmark 的任务必须先产生确定性 Settlement；Web 的研究结果必须显示该 baseline/candidate/CI，不能因父任务后来超时而丢失。

### 2. 十分钟预算没有给收尾留下现实时间

- 现象：01、02 超过十分钟仍在执行；PDF、终态消息没有产生。
- 根因：允许 60 秒 finalization reserve，但消息 compose、critic、PDF Flow 和 ACK 的总时间可能超过数分钟；Event 只有自身 timeout，没有继承整个 Job 的硬截止。
- 修复：短任务有效收尾预算取“调用者声明”和“最多 300 秒/时长一半”中的较大值；LLM 消息 compose/critic 分别限时 60/45 秒；Event timeout 同时受 Job 绝对截止约束；截止后不再启动新 Event。
- 验收：十分钟运行应在约前五分钟停止开启新研究，在十分钟边界前完成或明确取消；不能再出现十七分钟仍无终态。

### 3. worker 缩容会把 Job 丢出 ready queue

- 现象：03 显示 running、没有 lease、仍有 ready Event，但调度索引里没有它。
- 根因：worker 在 Event 边界释放 lease 时没有把仍处于 running 的 Job 重新 schedule。
- 修复：释放前若 Job 为 running、无 current_event、存在 ready_event_ids 且未取消，则原子重新入队。
- 验收：动态 5→3 worker 后，未完成 Job 可被其他 worker 继续认领；不存在 running + no lease + not queued 的组合。

### 4. Settlement 可以脱离用户原始成功条件宣布完成

- 现象：03 只生成数据可用性/脚本文件就可能判断 objective complete，原问题要求的窗口敏感性数值与图仍缺失。
- 根因：LLM 的 `objective_complete` 没逐条绑定原始 success criteria 和当前轮验证证据。
- 修复：决策必须输出 `success_criteria_assessment`；budget guard 要求每条为 met，且 evidence_refs 命中当前轮 verified evidence，否则驳回完成并继续或诚实停止。
- 验收：文件存在不能代替数值结论；缺任一冻结条件时 Settlement 必须列出未满足项。

### 5. 自进化把“读取过文件”当成“发现缺陷”

- 现象：05 连续启动七次高度相似的 autonomous evolution，均无真实 source target、baseline/candidate 或 production effect。
- 根因：只要 probe 到文件便生成通用 optimize opportunity；每次随机 opportunity_id 又被误认为新问题。
- 修复：自进化只有出现结构化、可复现的 Partner mechanism anomaly 才创建机会；使用问题内容与目标的稳定签名判重；没有机会或没有新目标立即结束。
- 验收：健康日志应得到 `no reproducible Partner mechanism defect`；同一问题不能靠新 ID 重跑；晋升仍必须有隔离 baseline/candidate、独立评价和生产重放。

### 6. 自进化没有发现本轮真实运行时问题

- 现象：它没有自行发现 worker 丢队、deadline 失守、父子 benchmark 结果丢失、报告验收误判，反而报告泛化的旧问题。
- 根因：审计输入偏向有限文件与旧规则，没有把 scheduler invariant、deadline deviation、child-parent outcome conservation、delivery reconciliation 作为确定性异常探针。
- 修复：增加调度失联、硬截止越界、重复 autonomous evolution、已确认子 benchmark 未进入父终态、必需报告缺失五类结构化 anomaly producer；不同 anomaly 分别冻结对应源码目标和复现器，不再全部硬编码成时间戳问题。只有 probe 可复现后才交给 LLM 诊断。LLM 负责解释和候选设计，确定性 probe 决定是否允许进入实验。
- 验收：给定三次重复自进化的真实日志，观察器必须产出稳定异常，候选必须指向 `partner/events/improvement.py`；健康日志仍为零候选。

### 7. 主动学习“读了资料”，但没有可执行下游评价器

- 现象：04 读取 2 个来源，形成 3 个想法；第一个想法是文本到实验方案，系统却返回 adapter unavailable，effect=0。
- 根因：下游 matched comparison 只实现 atomic write、RRF 和 conflict detection 三种窄适配器。
- 修复：新增文本到实验 schema 验证、候选空间剪枝、多轨迹共识三类确定性适配器；无法匹配时仍必须 abstain，不能虚构改善。
- 验收：每个被采用想法都有冻结 intervention、相同 cases/budget、baseline、candidate、effect、失败条件；“读了来源”不能等同“学习有效”。

### 8. 主动学习与后续项目推进仍是两条断开的链

- 现象：独立学习能证明某种 Partner 合同分类能力改善，但尚未证明改变了分子生成或其他真实项目的下一行动。
- 根因：当前 adapter 测的是通用机制 fixture，缺少 adoption manifest 和下一项目回合对该 handoff 的消费回执。
- 修复方向：保留“机制层 matched comparison”和“项目层 downstream comparison”两级状态；报告必须区分 learned、mechanism_improved、project_consumed、project_improved。
- 验收：至少下一轮设计的 action signature、输入或 evaluator 明确引用 handoff；再用项目指标比较确认是否有效。

### 9. 真实 benchmark 结果没有进入 Web Outcome

- 现象：02 Event 日志中 benchmark 全部成功，Web/acceptance 却显示 baseline/candidate 为空。
- 根因：投影器只扫描 project round 文件，不读取 `benchmark.aggregate` 与 `benchmark.settlement` Event。
- 修复：从 Event 日志投影权威 benchmark aggregate、expectation、guardrails 和 Settlement；保留父任务终态与实验结果为两个独立事实。
- 验收：即使父任务 cancelled，网页也应显示“实验 confirmed；整项运行未完成”，不能抹掉实验，也不能把实验成功冒充全流程成功。

### 10. 独立主动学习/自进化 PDF 被验收误判为未生成

- 现象：04、05 的真实 PDF 已通过 QQ API 发送并获得 platform message ID，但 acceptance 只读取项目周期的 `cycle/report.json`、`report_ack.json`，因此报 missing。
- 根因：验收程序绑定单一 Flow 文件布局。
- 修复：验收同时读取 Event 日志、`report_manifest.json`、`improvement_message_ack.json`、`improvement_report_ack.json`；对比 PDF 当前 SHA 与 QQ ACK SHA。
- 验收：Web、QQ、PDF 三者引用同一哈希和 FinalRunState，不按 Flow 类型漏报。

### 11. 独立报告没有任何嵌入图片

- 现象：04 PDF 3 页、2206 字，05 PDF 2 页、1011 字，但图片数为 0；Event Flow 只以长文本出现。
- 根因：HTML 引用了 SVG，ReportLab PDF 没嵌入该图。
- 修复：由报告 Event 从同一个 `flow_graph.json` 生成浅绿色 PNG，并嵌入 PDF 附录；网页继续用 SVG。
- 验收：PDF 至少一张同源图，图只放运行附录；首要篇幅仍是研究/学习/自进化的真实内容。

### 12. 消息数量与信息价值混淆

- 现象：05 因七个重复子 Flow 发送大量“流程完成”；04 的高价值消息与 PDF 实际已发送，投影却只计一条。
- 根因：生命周期消息计数只看 compose Event；重复自进化制造消息；PDF 附件不计用户更新。
- 修复：先消除重复 Flow；验收将专用结算消息和报告附件纳入用户可见更新。长项目仍要求 5–20 个关键里程碑，单一学习/自进化任务要求约 3–12 个。
- 验收：消息应覆盖接收/关键决定/结果/报告，内容包含原因、动作、证据、判断、下一步；不得用 Event 数量填充。

### 13. 根 Job 完成与子实验成功语义混杂

- 现象：02 子 benchmark 成功，但根 Job cancelled；旧报告只能二选一地显示“完成”或“失败”。
- 根因：缺少 outcome conservation：组件结果和整项闭环终态没有分开建模。
- 修复：投影同时保留 component settlement 与 root completion；FinalRunState/报告按“已证明什么、全流程还缺什么”表达。
- 验收：任何子结果都可单独复算；根闭环只有消息、报告、ACK、记忆和必要审计完成才 completed。

### 14. LLM 调用量少不是唯一问题，调用位置更关键

- 现象：三小时五实例 token 消耗偏低；但 05 又能产生大量无效 Event。
- 根因：一些关键判断是模板化占位，另一些 LLM 调用被重复 Flow 浪费；缺少候选集、独立 critic、累计证据与下一动作判断的固定语义边界。
- 修复原则：在 hypothesis generation、candidate comparison、round decision、causal diagnosis、report narrative 使用 LLM；在事实读取、哈希、指标、guardrail、调度 invariant 用确定性代码。每次 LLM 输出必须被后续 Event 消费或产生明确 abstention。
- 验收：按“有效决策调用率”和“调用后行动改变率”评价，不以 token 总量本身充当效果指标。

## 下一轮验收标准

1. 先跑静态与行为 benchmark，确认历史版本可恢复、当前版本依赖正确。
2. 只跑一个 10 分钟 canary，验证硬截止、benchmark-first、报告与 QQ ACK；通过后再并发五实例。
3. 五实例分别验证：项目实质增量、冻结 benchmark、数据分析、主动学习下游改善、自进化真实缺陷。
4. 每项都比较：原始问题、Commitment、实际动作、真实证据、LLM 下一轮理由、Settlement、FinalRunState、Web、QQ、PDF、acceptance。
5. “Flow completed”不得作为效果证据；只有带哈希/数值/回执的业务产物可以改变结论。
