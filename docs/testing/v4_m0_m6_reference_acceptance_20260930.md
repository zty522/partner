# Partner v4 M0–M6 reference 验收（2026-09-30）

## 验收结论

v4 的 reference 基础层已从协议、运行时、任务集、matched arms、跨 Episode handoff、统计到 Web/PDF/QQ 交付顺序完成。最终机器验收全部通过，全仓回归为 **1505 passed / 4 skipped / 2 warnings**。本结论限于冻结的确定性 reference suite，不外推为开放世界能力或 Nature 论文证据。

## M0–M6

| Milestone | 实现 | 真实证据 |
|---|---|---|
| M0 | 冻结 Suite/Episode/Arm、预算、隐藏评价器哈希和硬门 | `manifest.json`、`sealed_evaluators.json` |
| M1 | 12 节点 Suite Flow、13 节点 Episode Flow；每步是 Event | 最终 Job 的 `completed_event_ids` 与 12 个 child Flow 记录 |
| M2 | 12 个 Episode；6 项目、3 学习、3 自进化；含负例与 shift | `tasks/v4_reference_suite.json`；协议验证通过 |
| M3 | 匹配 arm、相同公开输入、隐藏评测后置、确定性 Settlement | 12/12 checkpoint hard-pass；8 confirmed、4 rejected |
| M4 | 只允许已结算记忆进入后续 Episode | 3 项 memory、4 条跨 Episode effect link |
| M5 | 三 bootstrap seed、CI、utility uplift、Learning-to-Action、repair/false promotion、cost-effect | 三 Suite hard-pass；矩阵 all_hard_pass |
| M6 | 同源 MD/HTML/PDF/JSON、两张 SVG、Web/PDF/QQ ACK | 最终 PDF SHA 与 QQ component ACK 一致 |

## 最终运行

- Job：`job_8c39ce9dda8e4614`
- Suite：`v4_305be606c167655b`
- Episode：12/12 terminal
- mean matched effect：`0.4305556`
- effect bootstrap 95% CI：具体区间随预注册 seed 改变，三个 seed 下界均大于 0
- 项目 utility：baseline `0.5556`，Partner `0.9167`，uplift `0.3611`
- Learning-to-Action Gain：均值 `0.3333`，95% CI `[-1.0, 1.0]`
- repair@1：`1.0`
- false-promotion rate：`0.0`
- 跨 Episode effect links：`4`
- Web/PDF/QQ：均 acknowledged；QQ 回执绑定 PDF SHA-256 `5954fd71...2db`

主动学习区间跨零是有效结论：无效知识 Episode 中，读取并消费错误规则比“读取但不消费”更差，Settlement 正确拒绝。不能删掉该负例，也不能把 reference 平均效应解释为主动学习稳定提升。

## 修复过的假通过风险

1. 首个 canary 的父 Flow 被 benchmark public-only mask 隐去 suite 输入，导致 `suite_path is required`；已只对 subject child 隐藏 evaluator。
2. 多 Episode 曾共用 Job 工作目录并覆盖同名证据；现按 `suite/episodes/<episode_id>/` 隔离。
3. 聚合曾按文件名字母序而不是冻结 schedule；现严格按 schedule。
4. 初版“消费”只发生在 Episode 内；现由前一 Episode Settlement 发布只读 memory，后续明确消费。
5. Suite hard-pass 曾未纳入全部 checkpoint hard checks 和错误晋升率；现进入权威 Settlement。
6. 初版交付只检查本地文件；最终链由专门 delivery 与 delivery_ack Events 等待 QQ `.sent`，并核对冻结 PDF SHA。

## 尚未证明

- reference policy 是确定性微任务策略，并非真实 LLM 自主生成科研 Event DAG；
- 未在真实分子生成长期任务上做多项目 seed 与独立 holdout；
- 主动学习总体效应未达到稳定正区间；
- 自进化 corpus 仍以受控 prefix 缺陷为主，尚需自然历史缺陷和真实生产保持测试；
- 三个 seed 改变 bootstrap 抽样，但执行策略本身确定，不能当作三个独立现实样本。

真实 v4 pilot 已随后完成，见 `docs/testing/v4_m7_real_pilot_acceptance_20260930.md`。reference 结论仍保持独立，不能用真实 pilot 回写 reference 分数。
