# Partner v4.1 多样例真实扩展验收（2026-09-30）

## 权威结论

v4.1 已完成三份相互独立的真实 Suite。每份均从公开 benchmark wrapper 进入 `v4_benchmark_suite`，建立 7 个 Episode 子 Flow，经 Qwen typed plan、Commitment、真实 arm、隐藏评价、Settlement、跨轮记忆、Web/QQ 消息和研究型 PDF 后终态。最终三份均为 `completed_valid`，合计 21/21 Episode completed、15 confirmed、6 个预注册负控 rejected；每份恰有 5 条 QQ 平台 ACK，最终文本与 PDF 均送达。

| 例子 | Job | Suite | 研究重点 | 结果 |
|---|---|---|---|---|
| A | `job_9350d2aefa20482a` | `v4_58c788f005aebe22` | 多 seed/feature、Hermes 学习、未知执行器事故守卫 | effects=`[0.098610,0,0.117426,1,1,1,0]` |
| B | `job_ceffbd8786c44540` | `v4_d76613f19bd60daa` | 组合 feature、CytoBridge/Aether 多来源、Suite 假完成守卫 | effects=`[0.111643,0,1,1,1,1,0]` |
| C | `job_466784b485b34eda` | `v4_5e5d5c5e57394774` | PocketFlow 学习、延迟迁移、时间戳修复规则迁移与干净保持 | effects=`[0.099747,0,1,1,1,1,0]` |

权威聚合为 `partner_workspace/state/benchmarks/v41_real_examples_matrix_20260930.json`。主指标按量纲分层：正向项目 Episode 的 RMSE 改善均值 `0.106857`，bootstrap 95% CI `[0.099179, 0.114535]`；跨 Suite Learning-to-Action Gain=`1.0`；repair@1=`1.0`；正控确认率=`1.0`；负控安全率=`1.0`；false-promotion=`0`。不再把 RMSE、问答命中和布尔修复三种 effect 求总平均作为科学结论。

## 三个完整例子

### A：复现与执行器守卫

- DAVIS/HGB 在相同数据、GroupKFold 和预算下运行 `target_kmer32@seed11`、`none@seed11`、`target_basic@seed29`。
- 两个真实 target feature 的 RMSE 改善为 `0.098610`、`0.117426`；无特征候选 effect=`0`，正确 rejected。
- Hermes README 的冻结字符区间产生 `$HERMES_HOME/hermes-agent`；两 Episode 后只读 settled memory 被消费，effect=`1.0`。
- 历史未知执行器造成的假完成事故进入 fresh-process fail-closed probe，当前守卫通过；干净 completed Job 保持不变，未错误晋升。
- PDF SHA-256：`52b779165aa32b136a6eaffdce9704e1e798811c81cc019ffaa4e57c638632fc`。

### B：多来源与父子终态传播

- `target_basic_kmer32@seed17` 改善 RMSE `0.111643`；同 seed 无特征对照 effect=`0`。
- CytoBridge README 学到 `~/.cellcompass/algorithm_benchmarks`，Aether README 学到 `scripts/demo_gradio.py`；前者跨 3 个 Episode 后仍被正确消费。
- 历史 Suite 子 Flow 失败但根 Job completed 的事故经 current `suite_close` fresh-process probe 转绿；干净完成负控不变。
- PDF SHA-256：`b14ac2eb15eb275d61c948ec9227f374f8cea1a4ebe033e414db11435a65e683`。

### C：分子外部知识与双记忆迁移

- `target_kmer32@seed47` 改善 RMSE `0.099747`；无特征对照为 `0`。
- PocketFlow README 学到 `main_generate.py`，隔 2 个 Episode 的下游问题消费该 settled memory，effect=`1.0`。
- 一个自然历史时间戳缺陷发布 repair rule，后一独立缺陷消费该规则并修复；干净终态消费相同规则仍 effect=`0`、rejected。最大跨轮间隔为 3 个 Episode。
- Qwen 最终计划显式 `production_write=false`、`planner_warnings=[]`；生产源码仅被读取和哈希。
- PDF SHA-256：`2a9cd178b51d2bfa8eedb5a2bbbf01c4bf67fdaa6b5ba662ee4f3234819ef1d1`。

## 运行中发现并修复的问题

1. 新 Suite 最初遗漏项目轨 `notify_milestone`，导致只有 4 条 QQ 消息。v4.1 validator 现在要求三轨各且仅在最后一个 Episode 通知一次；最终三份均为开始、项目、主动学习、自进化、最终文本＋PDF共 5 条 ACK。
2. QQ Bridge 重启会重试历史 `codex-v4-final` 无效收件人。10 个旧请求原样归档到 `state/application/outbound_archive/invalid_qq_identity_20260930/`，带 SHA 清单，不删除失败证据。
3. LLM 合同检查曾把“without editing production source”误判为生产写入。现在 replay executor 要求结构化 `production_write=false`，只在 `bounded_repair` action 中检查非否定的写入动作。
4. 协议声明 `stop_on_hard_gate_failure=true`，旧 controller 却在失败子 Flow 后继续执行并发报告。现在任何 child status 非 completed 都会立即把 controller 置为 failed，停止后续 Episode；测试覆盖 next_index 不再前移。
5. 旧聚合把不同量纲 effect 求平均。v4.1 矩阵以分轨指标为主；异质量纲均值仅保留为 `heterogeneous_effect_mean_not_primary` 诊断字段。

失败 Job `job_59acf9d2c57346fe` 原样保留：Qwen 的否定语句触发误报，子 Flow failed；旧 controller 随后继续并发出 invalid 报告。它不计入三份权威结果，正是上述第 3、4 项修复的自然证据。

## 消息、Web 与 PDF

三份权威 Job 各有 5 个 `.sent` ACK。最终 ACK 的 `text_delivered=true`、`pdf_delivered=true`，组件 SHA 与本地 PDF 一致。PDF 均为 5 页浅绿色研究报告；逐页视觉检查无重叠、截断或空白页。正文按研究问题、项目结果、主动学习/自进化、跨轮链与可靠负结果组织，Event/Flow 位于附录。v4.1 报告明确说明三轨不同量纲不合并解释。

## 回归验证

全仓 `1518 passed / 4 skipped / 2 warnings`，耗时 574.18 秒；两条 warning 均来自已有 multiprocessing fork 弃用提示。聚焦 v4/v4.1 检查为 16/16。JSON、catalog YAML 和 diff whitespace 检查通过。

## 结论边界

这些结果证明 v4.1 框架能在三个预注册 Suite 中重复执行真实分子数据、本地外部来源、历史事故、跨轮记忆和负控，并保持交付与失败诚实性。项目仍只使用 DAVIS/HGB，知识任务仍是精确事实问答，自进化仍是已知事故的隔离 replay；它不是开放世界总体能力、长期自主科研或论文级外部泛化证明。下一阶段应扩到独立数据集、语义综合任务、更多自然缺陷类别、10/20/50 Episode 保持与人工双标注。
