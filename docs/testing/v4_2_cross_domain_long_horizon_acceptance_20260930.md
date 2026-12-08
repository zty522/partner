# Partner v4.2 跨域、语义综合与长间隔记忆验收

## 权威运行

| 实例 | Job | Suite | Episode | confirmed / rejected | hard pass | memory lag |
|---|---|---|---:|---:|---:|---:|
| 01 | `job_c292d84634e8468e` | `v4_6090dbb1488737fe` | 12 | 8 / 4 | true | 7 |
| 02 | `job_d05bf2e6801f4cd0` | `v4_51b7d1db948841f2` | 12 | 8 / 4 | true | 7 |

两套输入分别使用不同 bootstrap/split seed。聚合机器结果为 `~/partner_workspace/state/benchmarks/v42_cross_domain_matrix_20260930.json`。

## 项目轨

GSE186507 年龄预测使用冻结 hash split，在 calibration 行学习 group residual，在 evaluation 行计算 RMSE；candidate 不读取 evaluation 标签做校准。两套正向 improvement 分别为 `0.264190` 和 `0.475784`，相应 `none` 负控均为 `0`。DAVIS/HGB 的 target-kmer 正向 improvement 分别为 `0.103868` 和 `0.099747`，相应 `none` 负控均为 `0`。

四个正向项目 effect 的均值为 `0.235897`，描述性 bootstrap 95% CI 为 `[0.101808, 0.382805]`。该聚合只比较同为 RMSE 改善的正向项目 Episode；异质量纲总体均值明确标注为非主指标。

## 主动学习与长间隔消费

`multi_source_synthesis_v1` 实际读取并哈希：

- *Self-Evolving World Models for LLM Agent Planning*；
- *Stress-testing LLM agents in robotic chemistry lab*。

隐藏评价器要求输出同时包含“deployment-time context / parameters frozen”和“physical executability / replanning”。两套均得到 `no_read=0`、`read_not_consumed=0`、`read_and_consumed=1`，证明收益来自内容消费，不来自读取动作本身。Settlement confirmed 后发布结构化记忆；经过 7 个 Episode，`settled_structured_memory_v1` 再次得到 C−B=1，并在 memory audit 中留下 source→memory→consumer→effect 因果边。

每套还保留一个无关来源负控并正确 rejected，以及一个 Hermes 本地来源事实正控。每套 Learning-to-Action Gain 均值 `0.75`，95% CI `[0.25, 1.0]`；两套之间的均值也是 `0.75`。

## 自进化

三类自然/历史缺陷正控均以隔离副本或 fresh process 执行：终态时间戳倒置、Suite hard gate 假完成、未认证 QQ recipient 进入 outbox。两套的三类正控全部 confirmed，干净终态 retention 负控全部 rejected。聚合 repair@1=`1.0`、production retention=`1.0`、false-promotion=`0`。

QQ 身份修复位于实际 delivery 边界。真实 Partner 工作区必须把 bare OpenID 或实例前缀引用解析到对应实例的 `bot_id.json` allow-list；合成标签不能生成 queue 文件。

## 运行时可靠性发现

开发性运行 `job_d05a32f184184cff` 暴露共享 worker 的 read-before-claim 竞态。另一个 worker 在 9p 临时替换空窗读取 Flow，会把正常 Job 错误隔离为 `flow_missing`。现在 shared worker 先取得 DB lease，再读取、判断和推进 Flow；聚焦回归覆盖 worker 与 v4 runtime。

开发性运行 `job_a58107986d6d4824` 暴露实例 02 的 evolution-cycle 消息门误拦 v4 专用 start message。专用 compose Event 现在携带已审查收据，普通循环消息的 critic 门保持不变。两次失败均保留，不纳入效果统计。

## 产物

- 实例 01：[PDF](~/partner_workspace/state/benchmarks/v4_suites/v4_6090dbb1488737fe/V4_2_LONGITUDINAL_REPORT.pdf)、[Web](~/partner_workspace/state/benchmarks/v4_suites/v4_6090dbb1488737fe/index.html)、[机器结果](~/partner_workspace/state/benchmarks/v4_suites/v4_6090dbb1488737fe/suite_result.json)
- 实例 02：[PDF](~/partner_workspace/state/benchmarks/v4_suites/v4_51b7d1db948841f2/V4_2_LONGITUDINAL_REPORT.pdf)、[Web](~/partner_workspace/state/benchmarks/v4_suites/v4_51b7d1db948841f2/index.html)、[机器结果](~/partner_workspace/state/benchmarks/v4_suites/v4_51b7d1db948841f2/suite_result.json)

PDF 共 5 页，正文先呈现研究问题、跨域项目结果、学习三臂、长间隔因果链、可靠负结果与边界，Event/Flow 和硬门位于附录。报告图的 E01–E12 与同页 Episode 表一一对应。

## 结论边界

v4.2 证明当前 Partner 能在两个项目域、两篇本地论文、三类历史缺陷和两个 seed 上重复完成可归因闭环。它仍不证明开放世界总体泛化、长期自主科研成功率或新缺陷上的修复能力。下一阶段需要未见留出集、人工双标注和更长保持曲线。

最终全仓回归为 `1521 passed / 4 skipped / 2 warnings`，耗时 556.37 秒。
