# ADR 0092：有界应用任务的认知、主动学习回归与同源交付

状态：Accepted  
日期：2026-09-11

## 背景

Sprint 33 的三条黄金链分别可运行，但真实 02 组合验收暴露了四个拼接缺口：Application Job 的三遍意图 Event 没有稳定先于业务派发；项目数据缺口可能被误归为 Partner 故障；外部学习完成后可能只生成报告而未消费证据；有界任务完成后，QQ 终态与 PDF 可能因实例先退出而滞留本地。

## 决定

1. `enqueue_work` 必须先执行 `atomic_user_intent_enrichment`。配置为 `three_pass_required` 时，三份模型审议未形成可解析契约即拒绝派发，禁止用模板冒充理解成功。
2. 三遍意图采用“审议与结构编译分离”：保留观察、反方、综合角色；格式失败时只允许一次同角色短契约编译。JSON 提取扫描所有合法对象，不能被 reasoning 中未闭合的大括号永久劫持。
3. 分子数据合同缺口属于 `external_active_learning`，Partner 执行、验真、参数或交付机制故障才属于 self-evolution。ChEMBL 有界获取 Event 保存来源 URL、响应哈希、冻结 CSV、真实结构图与采用边界。
4. 外部学习返回原项目后，下游必须实际读取冻结证据。`learning_handoff_consumed=true` 只有在计划声明的 evidence path 存在且出现在真实输入中才成立。
5. 分子 matched Candidate 的 `supported` 同时要求点估计门和至少一个期望方向指标的双臂 2000 次 percentile-bootstrap 95% 区间不重叠。点估计改善而区间重叠只能记为证据不足，不得晋升。
6. Application 终态合并 Task、Receipt、evidence archive 的产物，不能因 governance bookkeeping 文件非空而漏掉 PDF。QQ 同一 Bot 返回简洁终态和最多一份 PDF。
7. BLOCKED 有界实例存在待发送 application outbound 时，可仅为渠道交付临时入槽；该条件不得把状态改成 `WAITING` 或播种新业务动作，发送后自动退出。

## 真实验收

- 首次 Job `job_2fbb7d5ae3e74406` 完成项目数据就绪度审计，识别外部数据缺口；主动学习 Task `f04c01cd-cda7-476a-94c6-a817dcea803f` 从 ChEMBL 官方 API 接入 40 条记录、26 个唯一分子、8 个骨架，并把冻结 CSV 带回项目。
- 回归 Task `a8426a52-b3a2-458f-ae0b-e65811660f02` 实际消费该 CSV，证明 handoff 路线可执行；同时发现仅凭点估计把 MaxMin 记为 supported 的合同不一致。
- 修正 Job `job_5cb659ae87814091`、Task `c1b00a7b-5562-434d-b478-726e924fc67d` 再次真实运行：点估计门通过，但四个期望方向 bootstrap 区间均重叠，最终 `falsified_or_tradeoff_failed`、不晋升。QQ 文本和唯一修正版 PDF 均获得真实发送回执。
- 旧点估计假阳性 trajectory 与修正版初始通用失败 Reward 均通过 append-only revision 纠正为 `business/hypothesis_falsified`、Reward `-0.1`；原始行不改写。后续同类负实验在首次落账时直接使用该语义，不再误奖 `+0.8` 或误罚为执行失败 `-0.45`。
- 该业务假设被否证，没有触发 Partner 自进化。它是项目负证据，不是框架故障。

## 边界

本 ADR 证明一条 02 有界组合链和诚实否证，不证明分子算法持续改善、跨项目长期成熟或生产 Candidate 晋升。所有实例在验收后保持暂停。
