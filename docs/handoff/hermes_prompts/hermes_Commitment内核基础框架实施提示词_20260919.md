# 给 Hermes：实现“会赌的自闭环”Commitment 内核基础框架

这是用户最新授权和本轮唯一目标：在保留现有 Partner 的前提下，建立一个干净、独立、可测试的 commitment 内核，用真实的“提出方向→选择并冻结→有界执行→独立测量→证据结算→停止/继续”状态机表达“会赌的自闭环”。请直接实施、执行离线测试并交付可运行的纵向样本，不要只写方案或下一轮命令。

本轮不是继续扩建旧自主循环，也不是重写完整 Partner。现有 Partner 是真实环境和以后对照基线；新内核是唯一新增核心。不得把本任务重新扩张为世界模型、多 Agent、QQ、Web、PDF、长期无人值守或完整论文实验。

## 一、开始前必须确认的当前事实

1. 完整阅读仓库 `AGENTS.md`、`docs/README.md`、`docs/current_status.md`、`docs/handoff/reading_order.md`，再读：
   - `docs/archive/conversations/world_model_discussion_raw_20260918.md`；
   - `docs/sprints/sprint_37_完成信号驱动自主循环与外部索引修复.md`；
   - `docs/architecture/event_flow_runtime.md`；
   - 与 benchmark、项目执行、索引和记忆有关的当前权威文档。
2. `docs/archive/conversations/world_model_discussion_raw_20260918.md` 是思想形成过程，不是逐条实现清单。其核心可执行含义是：系统应在证据不足时保持已验证方向，在强证据出现时允许改变；每次改变必须有冻结预期、真实结果和可追溯结算。不要实现其中早期列出的15项功能，也不要把后面的数学草图当成已证明定理。
3. 当前生产自主拓扑已经停止。权威运行库曾记录139个queued、20个未结算running；这些是历史积压，本轮不得启动、领取、取消、重写或批量处理。
4. 当前仓库HEAD可能已不是Hermes上一轮结束时看到的状态。开始时记录HEAD、工作树状态和相关文件哈希。若存在其他会话的新变更，保留它们，不覆盖、不回退。
5. 最近的`debug`提交范围很大。不要借本轮整理全仓、重写历史或删除已有文件；本轮需要形成边界清楚的新增实现和可审查差异。

## 二、开发隔离方式

优先从当前HEAD建立独立Git worktree：

```text
~/partner_commitment
```

分支建议：

```text
feature/commitment-kernel
```

创建前先只读检查路径和分支是否已存在；已存在时检查其来源和状态，不能删除、强制覆盖或复用不明工作树。如果因环境原因无法建立worktree，在当前仓库新增模块也可以，但必须使用独立测试workspace，且不能触碰生产运行状态。

所有实现、测试和文档都应保留在Partner同一代码库中。不要创建一个永久分叉的`partner_v2`产品，也不要复制现有Application、Event、QQ、Web、索引或领域执行器。

## 三、内核的准确职责

内核只负责以下闭环：

```text
读取冻结状态
→ 识别一个可证伪问题
→ 提出有限候选
→ 选择一个方向并明确舍弃项
→ 冻结预期、失败条件、评价协议和预算
→ 请求执行一个有界动作
→ 接收外部执行结果
→ 由独立评价端口测量
→ 比较预期、基线和实际结果
→ supported / falsified / inconclusive / invalid / blocked
→ 形成经验并停止，或在剩余预算内创建下一轮
```

必须明确区分：

- LLM提出的判断与机器确认的事实；
- 候选改善与允许发布；
- baseline已有失败与candidate新增回归；
- 项目结果与Partner自身进化；
- 执行成功与科学假设得到支持；
- 一次经验、跨场景习惯和纵向成长。

LLM可以提出候选、理由和预期，不能直接写最终状态、外部指标或宣布自己成功。

## 四、新模块边界

在仓库中新增一个小而完整的包，建议结构如下；若根据现有命名规范做微调，需要保持同样清晰的职责，不能合并回旧`instance_native.py`或大型Event文件。

```text
partner/commitment/
├── __init__.py
├── models.py
├── state_machine.py
├── ports.py
├── proposer.py
├── selector.py
├── freezer.py
├── evaluator.py
├── settlement.py
├── policy.py
├── store.py
└── runner.py
```

相应新增：

```text
partner/events/commitment.py
partner/application/commitment_adapter.py
benchmark/commitment/
benchmark/studies/commitment_loop/
```

其中：

- `models.py`只放稳定数据合同与序列化验证。
- `state_machine.py`拥有状态转换真值；LLM和Event runner都不能越过它改终态。
- `ports.py`声明读取状态、提出候选、执行动作、独立评价、外部学习、后果预测等端口。
- `store.py`提供append-only、hash-chained、可恢复、幂等的记录，不扫描全树。
- `runner.py`只编排一个Bet的有界生命周期，不启动无限循环。
- `commitment_adapter.py`只做现有Partner与内核的薄适配，不复制业务逻辑。
- `partner/events/commitment.py`把内核状态映射到现有Event Fabric；Event Fabric负责调度/恢复，commitment内核负责语义。

本轮可以预留`ConsequenceForecaster`和`ExternalLearningRequester`端口，但只提供`Null/Shadow`实现。不得因此实现世界模型或主动学习大循环。

## 五、核心数据合同

至少实现以下不可混淆的类型。字段可按现有schema风格扩展，但不能删掉语义：

### CommitmentRecord / BetRecord

- `bet_id`、`schema_version`；
- `partner_id`、`project_id`、`run_id`；
- `question`：本轮唯一可证伪问题；
- `context_snapshot_ref`及其hash；
- 有限`candidates`；
- `selected_action`；
- `rejected_alternatives`及选择理由；
- `expected_effects`：指标、方向、阈值；
- `falsification_conditions`；
- `evaluation_protocol`；
- `baseline_ref`；
- `budget`：墙钟、模型调用、动作次数、轮数；
- `commitment_policy`：最早允许转向时点、提前停止条件；
- `code_version`、`data_version`、`model_config_ref`；
- `status`、`revision`、创建/更新时间；
- 冻结内容hash。

### ExecutionReceipt

- 请求的动作和实际执行动作；
- 执行器身份与版本；
- 开始/结束时间；
- exit/status；
- 产物、日志和数据hash；
- 调用/时间预算实际消耗；
- 是否发生人工干预；
- 幂等键。

### OutcomeMeasurement

- 指标名称、值、方向与单位；
- 测量来源和评价器版本；
- 与Agent输出隔离的证据引用；
- 缺失原因；
- 有效性判断；
- 测量前后Agent产物hash不变的证明。

### SettlementDecision

- `supported / falsified / inconclusive / invalid / blocked`；
- 每条预期的结果；
- baseline/candidate匹配比较；
- 新增回归；
- baseline既有失败；
- 发布资格，必须与改善结论分开；
- 继续、转向或停止的下一状态；
- 机器规则结论与LLM解释分开保存。

### ExperienceRecord

只允许由有效结算产生，绑定完整的状态—动作—结果—评价链。一次记录只算经验；本轮不得因为一次成功自动晋升为习惯或成长。

## 六、状态机与不变量

主状态至少包括：

```text
DRAFT → PROPOSED → COMMITTED → EXECUTING → MEASURED → SETTLED → CLOSED
```

异常终态至少包括：

```text
INVALID / BLOCKED / BUDGET_EXHAUSTED / CANCELLED
```

强制不变量：

1. 一个Bet只能有一个活动执行所有者和一个当前revision。
2. `COMMITTED`之后，问题、候选、选择、预期、失败条件、baseline、评价协议和预算不可原地修改；只能追加新revision，并引用原revision。
3. 没有有效`ExecutionReceipt`不能进入`MEASURED`。
4. 没有独立`OutcomeMeasurement`不能进入`SETTLED`。
5. `SETTLED`幂等，重复消息不得产生第二次经验或下一轮。
6. baseline与candidate使用相同输入、评价器、预算口径和冻结版本。
7. baseline失败且candidate同样失败属于既有阻塞，不是新增回归。
8. 预期达到但发布门失败时，允许记录“有改善但不发布”。
9. 预算按一个绝对deadline和累计调用计算，阶段转换不能重置预算。
10. 任何缺失、污染、评分异常都不能被记成零分或成功，必须使用`invalid/inconclusive`等真实状态。
11. 没有新证据时不能反复生成新候选或无限转向。
12. 每个runner到达终态或预算边界后必须停止，不自行播种无界Job。

## 七、存储与读取纪律

内核使用独立、明确的测试/实验目录，不接当前生产Job数据库。建议每个run：

```text
<workspace>/state/commitments/<run_id>/<bet_id>/
```

至少保存：

- append-only event stream；
- 当前物化状态；
- 冻结快照；
- execution receipt；
- measurements；
- settlement；
- experience record；
- manifest与hash链验证结果。

点读已知文件可以直接进行；历史查询通过索引/store API，不让普通状态转换执行`os.walk`或全树扫描。损坏hash链要fail closed并保留Issue，不能自动重写历史。

## 八、三种对照方法与benchmark骨架

从第一天就建立相同接口下的三臂对照：

1. `fixed_pipeline`：固定人工流程和预定动作策略。
2. `free_llm_loop`：LLM读取上一步结果后自由决定下一步，只受相同硬预算约束。
3. `commitment_loop`：本轮实现的冻结预期、证据结算和转向门。

三臂必须共享：

- 相同初始快照；
- 相同模型与采样配置；
- 相同工具/数据权限；
- 相同动作、时间和调用预算；
- 相同独立评价器；
- 相同seed集合。

benchmark至少定义并输出：

- 项目效用或任务质量；
- 无证据转向率；
- 强反证下继续坚持的错误率；
- 结算分类准确率；
- 无新证据的无效迭代率；
- regret或相对可用最佳动作损失；
- 人工干预次数；
- 模型调用、token、墙钟与工具成本；
- 已结算经验的后续消费率；
- 已验证能力的退化率。

先做确定性fixture和benchmark执行骨架。允许增加一个小型真实分子纵向样本，但不能用一个样本宣称三臂优劣、长期能力或论文假设成立。

## 九、必须实现的离线测试

测试必须验证真实行为，不能只检查源码里出现某个字符串。至少覆盖：

1. 全部合法状态转换和非法越级转换。
2. COMMITTED后试图事后修改预期被拒绝。
3. 重启、重复Event和重复结算不产生重复执行、经验或下一轮。
4. 两个并发结算者只能有一个成功。
5. 绝对deadline和累计预算跨状态恢复后仍生效。
6. baseline fail→candidate pass正确记目标改善。
7. baseline fail→candidate fail正确记既有失败。
8. baseline pass→candidate fail才记新增回归。
9. 预期全部达到但发布门失败，改善和发布状态分开。
10. 评价器异常、产物缺失、hash变化和非法读取reference时fail closed。
11. 外部评价不能被Agent输出或LLM自评分替代。
12. append-only hash链损坏可被发现。
13. 执行失败、blocked、cancelled和budget exhausted都能正确停止。
14. 三臂benchmark的初始状态、预算和评价协议一致。
15. experience只能从有效settlement产生，单次经验不能被标为habit/growth。

新增测试放入`benchmark/commitment/`。运行聚焦测试与必要的相关回归；不为追求全仓绿色而修改无关旧测试或业务代码。

## 十、纵向样本

离线状态机和fixture通过后，在完全隔离workspace中运行一个有界纵向样本。优先复用现有分子生成领域执行接口，但不能启动生产Application队列、watchdog或共享worker。

样本目标：

- 从真实或固定的分子项目快照读取状态；
- 形成一个可证伪问题；
- 最多提出3个候选；
- 选择1个并冻结预期；
- 最多执行2轮；
- 用确定性领域指标独立测量；
- 正确结算并停止；
- 产生完整可审计产物。

如果需要LLM提出候选，使用当前配置解析得到的DeepSeek Flash，严格限制调用次数，并记录实际provider/model/usage/latency。不得将LLM自评分用于最终结算。若领域依赖不可用，保留真实失败并完成确定性fixture纵向样本，不用伪造真实分子结果。

## 十一、本轮明确不做

- 不启动或恢复当前生产topology、watchdog、QQ Bot、Web服务或01—05长期任务。
- 不领取、取消、删除或重写当前积压Job。
- 不实现世界模型；只允许预留shadow端口。
- 不实现多Partner协同；`partner_id`只是身份字段。
- 不实现自动生产代码晋升。
- 不生成用户PDF或发送外部消息。
- 不把当前`instance_native`主链整体迁移到新内核。
- 不删除旧自主循环；本轮只建立可替代的干净核心和薄适配边界。
- 不借机整理全仓、修改gitignore、提交node_modules或重写历史。

## 十二、文档与交付

新增或更新：

- `docs/architecture/commitment_loop.md`：对象、状态机、不变量、端口和与Event Fabric的边界；
- 一个ADR：说明为什么保留旧Partner、在同仓库新增干净内核，以及何时允许接入生产；
- `docs/testing/commitment_kernel_acceptance_20260919.md`：命令、退出码、测试结果、样本路径、限制；
- 2026-09-19的自进化/主动学习人工评价记录中追加本轮架构决策；不得把本轮内核开发写成Partner自主进化成果。

最终报告必须给出：

1. worktree/分支/基线commit；
2. 新增和修改文件清单；
3. 状态机与全部不变量的实现位置；
4. 测试命令、通过/失败数量和失败分类；
5. 三臂benchmark是否只是骨架、是否实际运行、使用了什么数据；
6. 纵向样本的Bet、冻结预期、执行结果、结算及产物路径；
7. 是否调用LLM及真实模型/usage；
8. 确认生产进程未启动、积压Job未修改；
9. 当前还缺什么才能进入生产canary；
10. 明确区分“基础框架完成”“真实项目样本完成”“研究假设得到支持”。

完成上述内容后停止。不要自动进入世界模型、多实例、QQ/Web集成或长期运行阶段，也不要要求用户再次转发下一轮提示词才能完成本合同范围内的离线实现和测试。
