# 给 Hermes：Commitment 内核语义纠偏、复测与可审查提交

这是上一轮 Commitment 内核实现后的纠偏任务。请在现有独立 worktree `~/partner_commitment`、分支 `feature/commitment-kernel` 上继续工作，修复下面四个已经由 Codex 复核确认的语义问题，补充行为测试，重新运行隔离样本，并把源代码、测试和文档形成一个范围清楚的 Git 提交。完成后停止，不进入生产 canary。

本轮已经授权：修改该独立分支中的内核、benchmark、测试和文档；运行离线测试、隔离 fixture、RDKit 样本；必要时最多调用一次 DeepSeek Flash 验证结构化提案路径。禁止启动生产 Partner、watchdog、worker、QQ、Web 或处理当前积压 Job。

## 一、开始时固定现场

先读取：

- 仓库 `AGENTS.md` 与规定的文档入口；
- `docs/handoff/hermes_prompts/hermes_Commitment内核基础框架实施提示词_20260919.md`；
- `docs/architecture/commitment_loop.md`；
- `docs/decisions/0104-commitment-kernel-sidecar.md`；
- `docs/testing/commitment_kernel_acceptance_20260919.md`；
- 当前 `partner/commitment/`、`benchmark/commitment/`、`benchmark/studies/commitment_loop/` 和样本产物。

记录：

- main worktree与commitment worktree各自的HEAD；
- `git status --short --ignored`；
- 当前生产进程为0；
- 精确生产数据库 `/home/os/.local/share/partner/runtime/83d524ab71b932a6/jobs.db` 的状态计数及mtime。

不得使用无筛选的runtime目录glob来猜权威数据库；此前已经因此产生过误报警。不得修改main worktree、生产配置、生产数据库或历史积压。

## 二、修复一：隔离/合成/shadow样本必须禁止发布

当前单次分子样本得到：

```text
improvement_observed=True
publish_eligible=True
```

样本确实观察到QED代理指标改善，但它是隔离workspace、8个常见分子、单bet、单轮、允许列表变换，不具备生产发布资格。

请为Bet或Runner增加明确的执行/证据环境合同，例如：

```text
synthetic_fixture
isolated_sample
shadow
production_canary
production
```

要求：

1. `synthetic_fixture`、`isolated_sample`、`shadow`默认生成不可绕过的发布阻塞理由。
2. 只有明确的`production_canary/production`环境，并满足现有全部发布门时，才可能`publish_eligible=True`。
3. 环境字段必须冻结，不能由LLM或候选在结果出来后修改。
4. 分子样本重跑后应保持“观察到改善”，但必须为：

```text
publish_eligible=False
publish_blockers包含isolated_sample_only和single_episode_only（或等价稳定代码）
```

5. 本轮不能为了验证该字段而真正发布或修改生产代码。

## 三、修复二：达到阈值不等于相对 baseline 改善

当前 `settlement.py` 使用“所有预期达到”直接计算 `improvement_observed`，会把 baseline 原本已达到、candidate 只是保持的情况误写成改善。

请把至少三个概念拆开：

- `expectations_met`：candidate是否达到冻结预期；
- `improvement_over_baseline`：candidate是否按冻结方向和最小效应量优于baseline；
- `baseline_already_satisfied`：baseline是否本来已经满足绝对阈值。

预期合同应支持清楚的比较语义，例如：

- `absolute_threshold`；
- `delta_over_baseline`；
- `non_inferiority`；
- `guardrail`。

不要仅通过字段名字判断，机器规则必须按类型计算。

最低行为要求：

1. baseline fail、candidate pass且达到最小delta：`expectations_met=True`、`improvement_over_baseline=True`。
2. baseline pass、candidate相同：`expectations_met=True`、`improvement_over_baseline=False`、`baseline_already_satisfied=True`。
3. baseline pass、candidate在允许非劣界内：可以满足`non_inferiority`，但不能自动宣称改善。
4. baseline pass、candidate fail：新增回归。
5. baseline fail、candidate fail：既有失败，不是新增回归。
6. `supported`到底支持的是“绝对达标”“非劣”还是“改善假设”，必须在冻结问题/预期类型中显式表达，不能用一个布尔值混过去。
7. 保持旧`improvement_observed`字段时，必须将其严格定义为相对baseline的证据化改善，并在schema/doc中说明；也可通过有版本迁移的新字段替代，不能静默改变旧产物含义。

## 四、修复三：baseline必须是可验证证据，不是快照中的一个数

通用 `runner._baseline_observation()` 当前从冻结快照读取 `baseline_metrics`，再为它补上与candidate相同的输入、评价器、协议、预算和代码版本。这样会使“matched baseline”主要依赖声明，而不是执行证据。

请增加正式的baseline证据合同，至少包含：

- `BaselineExecutionReceipt`或可复用的通用`ExecutionReceipt(kind=baseline)`；
- `BaselineMeasurement`或带`arm=baseline`的独立测量；
- 输入/数据hash；
- 执行器与版本；
- 评价器与版本；
- 评价协议hash；
- 预算口径；
- 环境/依赖版本；
- 代码与处理变量描述；
- 产物hash及测量前后不变证明；
- 来源是本轮新执行还是满足兼容条件的历史冻结证据。

要求：

1. 一个裸`baseline_metrics`数值不能再获得`comparison.matched=True`。
2. 缺少baseline receipt/measurement或兼容证明时，结算必须`inconclusive/invalid`，不能用0或声明值补齐。
3. 可以复用历史baseline，但必须验证其输入、评价器、协议、环境和预算兼容，并引用不可变证据；不能只复制指标。
4. 分子样本已经真实执行identity baseline，请把该receipt和measurement正式交给通用runner/settlement，而不是在样本报告外围运行后再塞scalar。
5. baseline和candidate的原始产物、receipt、measurement均进入append-only存储与manifest。
6. 对baseline产物篡改、评价器版本不同、输入hash不同、协议不同、预算口径不同分别加fail-closed测试。

## 五、修复四：匹配实验必须允许“处理变量”不同

当前 `ComparisonProof.code_version_identical` 要求baseline与candidate代码版本相同。这对同一代码下的项目动作对照有时适用，但会使代码自进化实验在语义上不可能通过，因为candidate patch本来就是唯一应变化的处理变量。

请把比较合同改成“控制变量相同，处理变量显式不同”：

- `inputs_identical`；
- `evaluator_identical`；
- `protocol_identical`；
- `budget_comparable`；
- `environment_identical`；
- `harness_version_identical`；
- `baseline_treatment`；
- `candidate_treatment`；
- `treatment_diff_hash`；
- 必要时分别记录`baseline_code_version`、`candidate_code_version`。

要求：

1. 项目动作实验可以在相同代码下比较不同action。
2. 代码自进化实验允许candidate code不同，但差异必须与冻结candidate patch完全一致；除此以外的代码/环境变化视为污染。
3. prompt/config/Event参数实验同理，必须明确唯一处理变量。
4. “整个代码版本相同”不能继续作为所有实验的硬门。
5. 加测试证明：唯一冻结patch变化时可以matched；出现额外未声明文件变化时必须unmatched。

如需schema升级，明确从`commitment/1`到新版本的策略：旧产物保持原样可读，新代码不能回写历史；新实验使用新schema。不要伪造旧baseline所缺的证据字段。

## 六、修正样本和benchmark叙述

1. 将当前分子样本统一称为“隔离化学垂直切片”或等价准确名称，不再称“真实科研项目纵向样本”。
2. 保留它是真实RDKit计算、真实LLM提案、确定性独立测量这一事实，同时明确：固定8分子、单轮、代理指标、不代表生物活性或科研项目进展。
3. 样本选择器目前依据候选声明的expected_gain/risk选择。把这标为候选先验/提案信息，不得写成已验证预测；最终测量仍必须独立。
4. 三臂benchmark的`free_llm_loop`上一轮没有真实LLM client，只运行了贪心退化路径。manifest和最终报告必须写“free LLM arm未执行其定义行为”，不能只写“3臂均已测试”。
5. 本轮不要求形成真实臂间性能结论。可以用mock/确定性fixture验证接口；如确有必要验证新schema下的真实LLM提案，最多新增1次DeepSeek Flash调用。不要为补齐free arm消耗多seed在线预算。
6. benchmark继续强制`infrastructure_only=true`、`research_claim=none`。

## 七、必须新增或调整的测试

在保留上一轮79项行为覆盖的基础上，至少增加：

1. 隔离、合成和shadow环境永远不能publish。
2. production canary也只有满足其他门时才可能publish。
3. baseline和candidate均达标但无正delta，不算改善。
4. absolute、delta、non-inferiority、guardrail四类预期分别正确结算。
5. 裸baseline scalar不能matched。
6. baseline receipt缺失、measurement缺失、产物被改、评价器/输入/协议/环境不一致分别fail closed。
7. 历史baseline只有兼容证明完整时可复用。
8. 同代码不同项目action作为唯一处理变量可以matched。
9. 冻结patch作为唯一处理变量可以matched。
10. 除冻结patch外出现额外代码变化必须unmatched。
11. 旧schema产物只读兼容；不得升级后原地改写。
12. 分子样本结果为改善但不可发布。
13. benchmark报告明确free LLM依赖缺失，不能把退化规则标成真实LLM臂。

运行：

```text
PYTHONPATH=. python3 -m pytest -q -p no:cacheprovider benchmark/commitment/
```

必要时再运行与Event注册、薄适配器相关的聚焦回归。不修改无关旧模块来追求全仓绿色。

## 八、重新运行隔离切片

在一个新的、空的隔离workspace中运行修正后的分子切片：

- baseline必须通过正式baseline receipt/measurement进入内核；
- candidate按相同评价器、协议和可比预算执行；
- 输出新schema的comparison proof；
- 验证QED/SA/validity；
- 最终即使观察到改善，`publish_eligible`也必须为false并给出隔离/单样本阻塞理由；
- Experience仍只能是`level=experience`、`authoritative=false`；
- 不晋升习惯、成长或生产策略。

保留旧`sample_final`产物作为上一版本历史，不覆盖。新产物使用新的run_id和目录，并在文档中并列解释语义变化。

## 九、形成可审查Git提交

上一轮分支HEAD仍停在基线，新增代码大多未跟踪，`docs/`和`benchmark/`又被顶层ignore规则排除。本轮修复通过后，在`feature/commitment-kernel`分支形成一个范围清楚的本地提交。

要求：

1. 精确添加内核源码、Event薄映射、Application薄适配、benchmark源码、commitment测试和本轮相关文档。
2. 对被ignore的指定测试/文档可使用`git add -f`精确加入；不要修改全局`.gitignore`。
3. 不提交`benchmark_runs/`、临时workspace、缓存、`__pycache__`、凭据、API配置、node_modules或生产状态。
4. 提交前检查暂存清单和secret扫描，不把密钥、用户标识或绝对私人配置写入Git。
5. 提交信息准确描述“commitment kernel and evidence-grounded settlement”，不要使用泛化的`debug`。
6. 提交后报告commit hash、`git show --stat`摘要和剩余未提交内容。不得push、merge main或删除worktree。

## 十、文档更新与最终报告

更新：

- `docs/architecture/commitment_loop.md`；
- ADR 0104或新增一个纠偏ADR；
- `docs/testing/commitment_kernel_acceptance_20260919.md`；
- 当日人工评价记录。

必须明确写入：

- 新的改善、达标、非劣和发布语义；
- baseline证据链；
- 控制变量/处理变量比较；
- 旧样本为什么不能发布；
- free LLM臂尚未真正在线执行；
- 本轮仍不是研究结果或生产验收。

最终报告应包含：

1. 四个问题的根因和具体修复位置；
2. schema版本与旧产物兼容策略；
3. 新增测试、总通过数和任何失败；
4. 新隔离样本的baseline证据、candidate结果、改善判断及发布阻塞；
5. benchmark三臂各自实际执行了什么；
6. LLM调用次数应区分“本轮总尝试”和“最终样本记录”，不能只报最后一次成功；
7. Git提交hash和未提交产物；
8. 生产进程仍为0，生产DB计数和mtime未变；
9. 还缺什么才能进入真实项目两轮Bet canary。

完成这些纠偏、测试、隔离切片和本地提交后停止。不要接入`instance_native`，不要启动生产，不要处理139个queued/20个历史running状态，不要扩展世界模型、多Partner、QQ或Web。
