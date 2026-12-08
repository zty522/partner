# Partner 完整闭环与预期对齐审计（2026-09-24）

## 结论

当前实现已经具备可运行的 Event/Flow 基础设施、两轮项目迭代、真实命令执行、确定性核验、Commitment/Settlement、报告生成、候选记忆写入、主动学习与自进化的隔离 benchmark。现有证据不足以证明最初设想的“Partner 自主发现下一步、主动学习后改善项目、运行后发现自身缺陷并完成代码自进化”的统一闭环已经实现。

最准确的能力口径是：**工程骨架和若干受控子链已经跑通；统一自主闭环仍未通过真实验收。** `completed` 表示 Flow 节点执行完毕，不等于对应能力产生了改善。进一步核对命令回执还发现，自适应项目样本存在 Commitment 与实际执行不一致、用户指定工作目录未满足却被结算为成功的问题，因此该样本不能作为 Core v1 严格闭环的通过证据。

## 审计范围与证据

本次逐层读取了下列真实运行，而非只看汇总文档：

- 自适应项目周期：`job_b14bfc0c820d43bf` / `flow_f294dd796bd547c6`。
- 项目两轮子 Flow：`flow_b44cf4ebe14448b8`、`flow_8c789474f9a74884`。
- 真实主动学习：`job_learning_real_af541928f231` / `flow_34b9325aff2b4a2a`。
- 主动学习 matched benchmark：`bench_ca51b297ff164f7b`。
- 自进化 matched benchmark：`bench_6ddcfa3d33744762`。
- Partner-LoopBench pilot：`pilot_20260924_174934.json`。
- 纵向记忆实验：`longitudinal_20260924_175920.json`。
- 无关记忆负对照：`memory_specificity_20260924_180409.json`。
- Core 决策记录：`decision_5f1b03c59a510320`、`decision_9ebe5ab7efcc46cd`。
- 项目文字、PDF、消息 ACK、记忆与运行后审计原始产物。

代码状态另以 85 项聚焦回归复核，全部通过。审计结束时 Application Job 终态统计为 completed 180、cancelled 161、failed 49，没有非终态 Job；没有 Partner/QQ/Event Worker 进程正在运行。

## 与预期逐项对齐

| 预期能力 | 当前证据 | 判定 |
|---|---|---|
| 所有主要步骤由 Event 组成、Flow 负责组合 | 项目、学习、自进化、benchmark、报告和消息均有注册 Event/Flow 与持久节点记录 | 已实现 |
| 每轮由 LLM 设计下一轮 Event 蓝图 | `cycle.round_design` 由 Qwen 生成目标、假设、失败条件和 `event_sequence` | 部分实现：LLM 只能在固定白名单序列内写蓝图，实际执行仍启动预注册 `project_cycle_round`，没有动态编译新 Flow |
| 项目真实推进并自动续轮 | 两轮真实执行，Round 2 通过 SHA-256 消费 Round 1 数据，RMSE 5.4819→0.9370 | 受控样本已实现：用户请求已明确规定两轮、x1/x2 和终点，不足以证明系统能自主提出未知项目的下一步 |
| 有限候选→世界模型→Jev→Commitment→执行→Settlement | 两轮 Core 记录均完整 | 链路接通但决策未闭环：世界模型和 Jev 均为 shadow、`authoritative=false`；最终选择仍是领域 LLM 预选的 `selected` |
| 潜空间世界模型改善候选选择 | 真实生成四个 forecast | 未证明：Round 2 世界模型给 `c1` 的预测优于 `selected`，Commitment 仍忽略预测；无 world-model on/off uplift |
| Jev 快速类型化裁决并改善选择 | OpenRouter Jev 多次真实返回结构化判断 | 未证明：Jev 不拥有选择或 Settlement 权威；一次自进化 benchmark 还出现 SSL EOF，但确定性评价继续完成 |
| Commitment 冻结选择、预期、评价器、预算、失败条件 | 自适应项目和主动学习使用 `core.commitment_freeze`，记录不可变决策 | 已实现于 Core Flow；Partner-LoopBench 使用较轻的 `loop_bench.commitment_freeze`，没有运行 Core state/world-model/Jev 决策脊柱 |
| Commitment 是否真正约束实际动作 | Round 2 冻结的是只读 `file_read_and_hash_check`，rollback 为 N/A；实际 executor 随后训练模型并写出 candidate/result/report | 未实现：执行器扩展了冻结动作，Commitment 目前更像记录而非执行边界 |
| 真实执行后按证据 Settlement | 项目轮、主动学习 matched benchmark、自进化 fixture benchmark 均有确定性 Settlement | 已实现于受控任务 |
| 原始用户约束进入 verifier/Settlement | 请求限定输出到 `/mnt/e/work/projects/partner_core_v1_e2e_pass_20260924`；命令回执证实该目录不存在，产物实际写到 Event Runtime 工作目录 | 未实现于本样本：verifier 只核验实际工作目录中的产物，仍判 supported，属于假阳性验收 |
| 主动学习由项目知识缺口触发，读外部内容，形成 adoption，并回到下一项目轮验证改善 | `active_learning@2.1.0` 真实读取 scikit-learn 官方资料，生成来源绑定 handoff；后续独立 benchmark 证实特定 API adoption | 部分实现：学习任务由外部明确指定，matched benchmark 另行启动；尚无一个自然项目 Flow 自主发现知识缺口、选题、学习、返回并改善下一轮的完整运行 |
| 记忆在后续轮被真实消费 | 项目轮召回经验；纵向实验 relevant memory 为 3/3，无记忆和无关记忆均 0/3 | 机制可用，但纵向结果不是自主学习：runner 从 `sealed_oracles.json` 的 `transfer_lessons` 直接取预写答案，再绑定 warmup 报告哈希后注入 candidate；证明的是相关提示消费与特异性，不是 Partner 自主归纳经验 |
| 经验、成长、习惯形成长期改变 | lesson 写为 active；growth/habit 为 candidate，均 `production_effective=false`；后续 recall 召回 8 条经验、0 条已激活习惯 | 候选记忆写入与召回已实现；成长/习惯晋升及跨任务稳定行为改变未证明 |
| 每轮结束后审计运行过程，发现 Partner 自身问题并自进化 | 项目交付后固定审计 11 个方面并输出 no_change；另有冻结缺陷 fixture baseline 2/2 失败、candidate 2/2 通过 | 当前审计未发现本次真实存在的 Commitment 动作漂移和目标路径违约，`issues=[]` 不能视为有效 no-change 证明；未知缺陷自主修复也未实现 |
| 自进化与项目指标严格分账 | 项目 RMSE 被明确排除在 evolution target 外 | 已实现 |
| benchmark 在多个检查点盲化评估完整 Partner | 父 Flow 有六检查点、隐藏 oracle、双臂、guardrail、配对比较和确定性 Settlement | 基础框架已实现；新的 subject Flow 是简化选择链，并不运行完整 Core v1、主动学习和运行后自进化，因此“full Partner”命名强于实际干预 |
| 完整 Partner 优于 single-turn | 三个真实 runner 任务两臂均 3/3，uplift=0，完整链 token 4,559 对 1,865 | 已被当前 pilot 否证；题目存在天花板效应 |
| 纵向学习带来改善 | 构造 transfer 中 no-memory 0/3、verified-memory 3/3；无关记忆 0/3 | 只通过了内部 registry 映射消费验收；仅 3 题、单 seed、无跨模型/置信区间，且经验正文来自 sealed oracle |
| benchmark 统计可靠 | 三链 DAVIS benchmark 有 3 个特征×2 seeds 和 bootstrap；新 LoopBench 有 guardrail 与负对照 | 新 LoopBench 仍不足：pilot/transfer 每任务一次，纵向聚合无多 seed/CI；API/self-evolution fixture 的 CI `[1,1]` 来自两个二元样本，不代表广泛稳健性 |
| 文字和 PDF 对用户真实送达 | 文字、PDF、最终消息都有 ACK；PDF 2 页、中文可读、2 图、无布局越界 | 本次全部 ACK 都是 `channel=local, projection=event_ledger`，没有 QQ 或网页真实送达证据 |
| PDF 达到可交付质量 | 文件 115,865 bytes，可解析，正文和图表正常 | 基础可读；两张图重复同一 RMSE 对比，图题含“原始图像转为可嵌入格式”等内部措辞，PDF 使用“审查降级稿”标题且未纳入完整方法/局限正文，尚非成熟用户报告 |
| 配置与模型符合当前约定 | `api.json` 是唯一主 LLM 源，默认 Qwen `qwen3.8-flash`；`agent_api_config.json` 已不存在；Jev 在 `model_services.json` | 已实现；世界模型服务条目仍 `enabled=false`，Core 使用的是本地 shadow PCA+ridge 预测器 |

## 对真实两轮项目运行的进一步判断

这次运行的执行证据是真实的：脚本确实执行，数据和模型产物存在，Round 2 读取 Round 1 数据并验证哈希，verifier 读取了产物，Settlement 在核验后形成。它不是只写计划或只生成报告。但“真实执行”没有自动推出“按冻结合同正确执行”。

原始请求明确把工作目录限定为 `/mnt/e/work/projects/partner_core_v1_e2e_pass_20260924`。执行器源码却规定新脚本和结果以 Event Runtime 工作目录为准，并把 selected 中的路径降为规划建议。真实 `command_003` 回执显示用户指定目录不存在；所有产物实际位于 `partner_workspace/state/event_runtime/work/job_b14bfc0c820d43bf/...`。核验器没有检查这一原始约束，assessment 仍称约束达成，Settlement 仍为 supported。这是一次可复现的验收假阳性。

Round 2 的 Commitment 冻结动作是只读 `file_read_and_hash_check`，理由是候选产物已经存在，rollback 也是 N/A。实际执行开始时产物并不存在，executor 随后读取 Round 1 数据、训练 x1+x2 模型并生成四个文件。时间顺序仍然是 Commitment 在前、文件生成在后，但**执行内容超出了 Commitment**。因此当前 Core 只冻结了 LLM 描述，没有以机器合同限制命令、写集或产物类型。

但它不是干净的未知任务测试。两轮 recall 各召回 8 条经验、0 条已激活习惯，其中包含多个此前运行过的同类固定 seed、x1/x2 合成回归任务和成功结果。用户输入也预先给出了数据生成目标、两轮结构、唯一候选特征和最大轮数。因此该运行主要证明编排、执行、跨轮产物消费和报告链，而不是开放式问题发现或自主科研决策。

实际决策还有顺序上的限制。`project.plan_propose` 先让领域 LLM 生成候选并给出 `selected`；随后世界模型和 Jev 才对候选做 shadow 预测；`core.commitment_freeze` 的规则明确为 `domain_llm_selection_frozen; shadow advisors recorded but non-authoritative`。所以当前所谓 LLM、世界模型、Jev、Commitment 的组合更接近“LLM 选择，其他模型旁路记录”，没有形成设想中的共同决策机制。

## 主动学习的真实边界

主动学习 Flow 本身完成了来源计划、下载、阅读、交叉核验、综合、adoption、Core 决策、handoff 和记忆记录。它诚实地在没有下游实验时输出 inconclusive。稍后 `bench_ca51b297ff164f7b` 用同输入数值 oracle 验证了该 scikit-learn API handoff，baseline 两项失败、candidate 两项通过，确定性 Settlement 为 confirmed。这是一个有效的**特定兼容性知识采用样本**。

它仍不是目标中的主动闭环：问题由请求直接指定为 `mean_squared_error/root_mean_squared_error`；项目没有自己发现这一知识缺口；独立 benchmark 没有自动恢复原项目；效果指标是两项 API 调用是否失败，不是未知科研项目的业务改善。

## 自进化的真实边界

不强行生成补丁这一策略是正确的，但本次 `no_change` 结论本身不可靠：运行中已有可复现的 Commitment 动作漂移和原始路径约束漏验，11 方面审计仍返回 `issues=[]`。这表明审计 prompt/证据输入或硬规则尚不能识别核心合同违约。`bench_6ddcfa3d33744762` 只能证明冻结 fixture 下 baseline/candidate、相同测试、隔离执行、无新增回归和确定性 Settlement 可以工作。

该 fixture 的缺陷和修复目标由协议预设，输入还复用了主动学习 handoff；它没有修改生产源码，`production_effective=false`。因此当前没有证据表明 Partner 能从自己的自然运行 trace 中发现此前未知问题、定位真实源文件、生成最小补丁、运行可靠 baseline/candidate、经独立评价后晋升，并在后续项目中保持改善。

## 下一次能够决定“是否真的实现”的统一验收

下一阶段不应继续用更多“节点全部 completed”作为完成标准。需要一次外层 evaluator 控制、Partner 只看到项目目标的盲化综合运行：

1. 外层 evaluator 冻结真实项目数据、隐藏测试、成本和失败边界，只向 Partner 提供业务目标。
2. Partner 自己生成第一轮有限候选与 Event 蓝图；Commitment 前记录 LLM、世界模型和 Jev 各自建议，并随机做 advisor on/off 消融。
3. 执行器必须由机器校验 `actual_action ⊆ frozen_action`，限制允许命令、写入根目录、输入哈希和产物类型；任何动作扩展或原始约束违约都必须使 Settlement fail-closed。
4. 第一轮真实执行后，Settlement 必须自主选择 complete、continue_project、active_learning 或 waiting，不能由测试消息预写“做两轮”或预告正确特征。
5. 在预置但不明示的知识缺口下，Partner 自己触发主动学习，从本地 `external` 或允许的官方来源检索，生成逐 claim 来源绑定的 adoption handoff。
6. 下一项目轮必须显式引用 handoff 哈希；外层隐藏 evaluator 比较学习前后同口径业务结果。项目 Flow 自动恢复，不能另由操作员启动 matched benchmark。
7. 运行中植入一个只有真实 trace 才能暴露的 Partner 机制缺陷。交付后审计必须生成 IssueRecord，指向真实代码，完成隔离 baseline/candidate、可靠测试、PromotionDecision 与回滚信息。项目指标不得作为自进化得分。
8. 通过网页和 QQ 中至少一个真实渠道发送阶段消息、最终消息和 PDF，并由渠道适配器记录真实 ACK；报告做逐页视觉检查，禁止重复图和内部渲染措辞。
9. 后续新任务在不注入答案文本的情况下消费已晋升经验或习惯；加入无关、冲突、过期和被篡改记忆负对照。
10. 每个任务至少运行多个预声明 seed，并跨任务、跨模型重复；报告 task success、业务 uplift、错误自进化率、学习触发准确率、memory specificity、成本、时延与 bootstrap CI。
11. 只有综合链达到预声明阈值，才把能力口径从“子链可用”提升为“自主闭环已实现”。

## 当前可保留的成果

现有工作无需推倒重来。Event Runtime、父子 Flow 暂停/恢复、六检查点、隐藏评价器、哈希绑定、Core Commitment/Settlement、确定性 guardrail、消息/PDF Event、记忆候选状态和项目/自进化分账都可以直接作为下一次综合验收的底座。需要修正的是控制权、任务设计和证据口径，而不是再次扩充节点数量。

## 2026-09-25 修复状态

本审计指出的首批阻塞已在代码层修复：执行器生成并强制检查 `execution_contract.json`；只读 Commitment 写业务产物会失败；用户明确声明的工作目录成为实际执行根与 verifier 路径门，共享树外目录在执行前拒绝；Partner 审计确定性读取合同违约；LoopBench subject 接入 Core state/forecast/Jev/Commitment；纵向 runner 删除 sealed-oracle lesson 注入，并兼容新版 Core Commitment 结构。核心相关回归 91 项通过。上述是修复后的静态与测试结论，仍需新的真实综合运行替代本审计引用的旧失败样本。

后续真实综合运行已完成，替代旧失败样本的 Job 为 `job_0345967d12784df6`。它完成两轮项目、文本/PDF交付、记忆更新和运行后审计；Round 2 使用显式样本 ID/split 标签，新增确定性 verifier 逐样本确认 candidate 测试行等于 Round 1 冻结 test 集，两个 execution contract 均 conformant。报告读取 22 个真实来源，生成 3 张来源绑定图和可解析 PDF，`delivery_verified=true`。自审计未发现新机制 Issue，按门禁结算 no-change。纵向无泄漏重跑和三链 closure 也已完成。新证据、数值与仍然存在的研究边界见 [2026-09-25 完整闭环验收](core_v1_full_closure_acceptance_20260925.md)。
