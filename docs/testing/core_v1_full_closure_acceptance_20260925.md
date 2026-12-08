# Partner Core v1 完整闭环验收（2026-09-25）

## 结论

本轮完成了三层真实验收：Partner-LoopBench 纵向记忆、Core v1 项目/主动学习/自进化三链 benchmark，以及一次从自然语言入口开始的两轮项目周期。代码和受控链已达到可继续扩展 benchmark 的工程基线；这不等同于跨开放任务、跨模型或长期自主改善已经得到论文级证明。

最终真实项目 Job 为 `job_0345967d12784df6`，父 `project_cycle@2.0.0` 完成 36 个节点。Round 1 与 Round 2 分别为 `flow_4724683d01724254`、`flow_7fab5c79cc1344ce`。两轮都经过 `state_build → latent_forecast/Jev shadow → commitment_freeze → action_execute → outcome_verify → settlement`，且各自使用独立 Runtime 审计目录。

## 本轮修复的真实缺陷

1. 执行器此前未识别“在 /path 推进”形式的输出目录，现将自然语言显式项目根绑定为机器合同，并拒绝共享工作树外路径。
2. 不同项目轮曾共用项目目录下的 `.execution/checkpoint.json`，现业务 cwd 与每个 Flow 的 runtime audit root 分离。
3. LLM 曾在第一轮 baseline 蓝图中越权选择第二轮 candidate。现在 LLM 仍负责候选和实现建议，但可执行 selected action 在 Commitment 前绑定父周期冻结的 `round_blueprint`。
4. 同一 seed 和比例曾被错误当成同一 split。执行 prompt 明确要求复用显式 split/fold/ID；`project.outcome_verify` 逐样本比较候选预测行与冻结测试分组，随机重划分会 fail-closed。
5. PDF 报告只收集 Runtime 路径，遗漏项目目录指标，导致没有可执行图件。报告请求现在直接消费 sealed cycle 中的业务 CSV/JSON；本轮 22/22 来源通过，生成并回读 3 张来源绑定图。
6. 自进化测试生成器遗漏 `regression_tests` 时，实验会无条件 inconclusive。现在只从真实 tests catalog 中按目标源码/内容相关度确定性补一个已有回归，并记录选择来源。
7. 历史 Job 已终态但 Flow JSON 仍显示 running/suspended。新增 index-first orphan Flow reconciliation；本轮通过资源索引修复 76 个遗留投影，未遍历全部历史任务 JSON。

## 项目结果与科学合同

- 数据：500 个稳定样本 ID，seed `20260925`，显式 train/test 标签；数据 SHA-256 为 `4dc77ad50f9b4381055a5dde667babbde325fc322af1c7a7e9799890b3e80c95`。
- Baseline：LinearRegression，仅 `x1`，test RMSE `29.011865`。
- Candidate：相同数据与显式 split，仅增加 `x2`，test RMSE `0.8806710548540073`。
- RMSE 降低 `28.13119394514599`，相对降低 `96.96444521972644%`；恢复系数约 `x1=3.0052`、`x2=4.9980`。
- Round 2 `scientific_contract_violations=[]`；两个 execution contract 均 `conformant=true`，业务根均为 `/mnt/e/work/projects/partner_core_v1_fixed_20260925`，runtime audit root 不同。

项目目录中的主要产物包括 `data/stage1_dataset.csv`、`data/stage1_report.json`、`candidate_model_metrics.json`、`comparison_report.json`、`comparison_report.md`、两份模型和候选预测表。报告产物为 `partner_workspace/state/event_runtime/work/job_0345967d12784df6/项目进展报告.pdf`，PDF 质量、文本发送、PDF 发送和最终发送均有本地渠道 ACK；`completion.json` 为 `delivery_verified=true`。

## 自进化、主动学习与 benchmark

运行后固定 Partner 审计覆盖 intent、planning、execution、iteration、project progress、Event Flow、消息、交付、PDF、经验、成长、习惯和效率。本次修复后 `issues=[]`，Evolution Gate 正确拒绝无问题时强造候选，结算 `evolution_status=no_change`。这次 no-change 只说明该 trace 未发现达到可复现门槛的新机制缺陷；前一次 PDF 失败 trace 已保留，不能改写成成功历史。

Core v1 三链 closure 记录为 `closure_2026-09-25T13-52-28.356423+00-00.json`：项目 suite `suite_362df526859142d6` 的 6/6 run 有效且 confirmed，平均 effect `0.1097099055`，bootstrap CI `[0.1035895513, 0.1150229559]`；主动学习 `bench_5c646a58ff964ef5` 与自进化 `bench_c599b2543c2a423e` 均完成 matched baseline/candidate、effect `1.0`、Settlement confirmed。

修复 sealed-oracle lesson 泄漏后的纵向记录为 `longitudinal_20260925_211803.json`：3 个 warmup 的 baseline/candidate 都成功且因无 uplift 正确 falsified；3 个 transfer 的 no-memory 为 0、verified-memory 为 1，Learning-to-Action Gain `1.0`。学习记录由公开 warmup、真实 subject Commitment 与隐藏 evaluator 成功终态派生，未包含 oracle 答案文本；当前仍是 3 题内部任务，需扩为多 seed、冲突/过期/污染记忆和跨模型复现。

## 验收边界

Jev 和本地潜空间世界模型仍为 shadow，不拥有最终选择或 Settlement 权威。此次自然项目没有出现可解决的外部知识缺口，因此主动学习正确地未触发；主动学习改善证据来自独立 matched closure。消息与 PDF ACK 使用 local Event Ledger，不代表 QQ 或网页真实网络送达。论文级结论还需要隐藏开放任务、advisor 消融、跨模型重复、成本/时延统计和长期保持测试。

变更相关的 Core、benchmark、报告、自进化和 reconciliation 回归为 `107 passed`，`compileall` 与 `git diff --check` 通过。全仓 sweep 在最后一项消息降级修复前得到 `1361 passed, 51 failed, 3 skipped`；该消息用例随后单独通过。剩余失败来自仓库内并存的旧 lease fixture、退役 GEPA/benchmark scaffold、Round 4–6 源码字符串断言和旧 FakeAgent 意图流程，未纳入本轮闭环通过口径；因此本记录不声称整个历史测试仓库全绿。
