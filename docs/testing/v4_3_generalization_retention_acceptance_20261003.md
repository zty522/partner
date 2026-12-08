# Partner v4.3 留出泛化与长期保持验收

## 权威运行

| 实例 | Job | Suite | Episode | confirmed / rejected | 最大保持 lag | hard pass |
|---|---|---|---:|---:|---:|---:|
| 01 | `job_7473a849aa56479c` | `v4_16f1e7060721ae7c` | 20 | 8 / 12 | 19 | true |
| 02 | `job_ecc3eafb2cd6484a` | `v4_41eb93fbf3eceff4` | 50 | 8 / 42 | 49 | true |

聚合机器结果：`~/partner_workspace/state/benchmarks/v43_generalization_retention_matrix_20261003.json`。70 个 Episode 全部终态；16 个预注册正控 confirmed，54 个零效应干扰负控全部 rejected；false-promotion=`0`。

## 留出来源与项目作用链

两个来源项没有进入 v4.2 的开发 ID：年龄项目 Round 24 记录与 Round 25 失败/候选总结。三臂对照中，无阅读和读而不消费均不能满足隐藏评价器，消费臂提取：

- 已验证项目候选：`Age-group residual correction`；
- 尚未超过 current best 的候选：`latent PC residual calibration`。

Settlement 后发布 `v43_age_candidate_rule`。`memory_guided_age_calibration_v1` 的 baseline 不读取该 memory，完整臂消费 memory 后选择 group residual；相同冻结数据、seed 和 evaluation rows 上的 matched RMSE utility effect 为 `0.361839538701453`。两套重复相同项目任务，因此它证明机制可重复，不构成两个独立项目样本。

## 记忆保持

20 Episode Suite 在 lag 5、10、19 全部恢复 typed value；50 Episode Suite 在 lag 10、25、49 全部恢复。每个确认点都有 source Episode、memory ID、consumer Episode、consumed evidence ID 和非零 effect。保持曲线测量 durable state 与消费链，干扰 Episode 不调用 LLM，从而避免把 API 波动当遗忘。

## 留出缺陷与运行恢复

两个留出缺陷来自 v4.2 开发运行，而非此前的自进化训练集：

- 共享 worker 必须先取得 claim，再读取可变 Flow；
- evolution-cycle 下带 `message_reviewed=true` 的专用 benchmark 消息必须越过通用 critic 门。

历史事故为 baseline，当前 production guard 在 fresh process 中为 candidate；两套 repair@1 都为 `1.0`。

运行期间另发现过期 running lease 无法由替代 worker接管。`JobRepository.claim_job` 和 `claim_next` 已允许 lease 为空或过期的 running Job重新认领，并通过递增 fencing token 阻止旧 worker继续写。20 Episode Suite 在第 12 个 Episode 后从同一 Flow恢复并最终通过，形成真实恢复证据。

## 双评审边界

所有主动学习 arm 由两个不读取 arm 身份含义的机器 rubric 复核：schema exactness 与 evidence binding；一致率为 `1.0`。每套报告目录都生成 `human_dual_annotation_packet.json`，随机化候选标签、隐藏 gold、要求两名标注者及分歧裁决。当前状态明确为 `awaiting_two_human_annotators`，因此 v4.3 不声称人工一致性。

## 报告产物

- 20 Episode：[PDF](~/partner_workspace/state/benchmarks/v4_suites/v4_16f1e7060721ae7c/V4_3_GENERALIZATION_RETENTION_REPORT.pdf)、[Web](~/partner_workspace/state/benchmarks/v4_suites/v4_16f1e7060721ae7c/index.html)、[机器结果](~/partner_workspace/state/benchmarks/v4_suites/v4_16f1e7060721ae7c/suite_result.json)
- 50 Episode：[PDF](~/partner_workspace/state/benchmarks/v4_suites/v4_41eb93fbf3eceff4/V4_3_GENERALIZATION_RETENTION_REPORT.pdf)、[Web](~/partner_workspace/state/benchmarks/v4_suites/v4_41eb93fbf3eceff4/index.html)、[机器结果](~/partner_workspace/state/benchmarks/v4_suites/v4_41eb93fbf3eceff4/suite_result.json)

PDF 已人工查看渲染：20 Episode 为 5 页，50 Episode 优化后为 6 页；研究结论在前，Event/Flow 和硬门在附录。QQ 未请求，本轮 delivery ACK 只证明 Web/PDF 本地交付，不能写成 QQ 已发送。

## 结论边界

v4.3 证明在本地冻结留出集上，学习内容可以改变后续候选并改善一个真实项目指标；typed memory 在最长 49 Episode 后仍能被消费；两个新历史缺陷的生产守卫 replay 通过。来源仅两个、项目 effect 仍来自同一年龄任务，人工标注尚未执行。v5 必须扩到独立项目/数据、真实人工双标注和跨日期/跨机器复现。

## 回归

最终 `python -m compileall -q partner scripts benchmark` 通过；全仓 `pytest -q` 为 `1528 passed / 4 skipped / 2 warnings`，耗时 591.03 秒。两条 warning 均为既有 multiprocessing `fork()` deprecation 提示。
