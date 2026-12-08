# v5 机器 pilot 验收

日期：2026-10-04

## 权威运行

- Job：`job_cbfe0d33c7834941`
- Flow：`flow_d878714eae73435f`
- Study：`v5_cf8917481fef0ea8`
- 根目录：`~/partner_workspace/state/benchmarks/v5_studies/v5_cf8917481fef0ea8`

## 验收结果

协议、环境、语料、消息、真实 Qwen matched 选择、32 臂消融、保持、自进化、人工门、复现门、统计、Settlement、Web/PDF、复现包、交付 ACK 和关闭全部达到终态。机器 Settlement 的 12 项检查全部为 true。

四项目成功率为 0.75，归一化 matched gain 均值为 0.3898，bootstrap 95% CI 为 [0.0722, 0.7075]，负迁移率为 0。该区间只描述四个冻结项目；不作开放世界总体显著性主张。

人工双盲、跨机器与跨日期三类外部证据未完成，因此最终状态是 `machine_complete_external_validation_pending`，而不是论文级完成。

全仓库回归：`1533 passed, 4 skipped, 2 warnings`，耗时 532.06 秒。warning 来自既有 multiprocessing fork deprecation，不是 v5 失败。

## 失败驱动修复

真实开发运行先后发现并修复两项问题：v5 父 Flow 被运行时误当作 benchmark subject 而丢失冻结输入；统计 Event 将 arm 字典误作哈希键。两项均在后续全链运行中验证。原始失败 Job 保留，不从证据中删除。
