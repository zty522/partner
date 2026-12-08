# 三链真实验收协议

| 链 | 冻结输入 | Candidate | 主要评价 | 成功最低要求 |
|---|---|---|---|---|
| 01 项目迭代 | 同一分子池、seed、预算和评价器 | 未试过的方法或新分子集合 | validity、uniqueness、QED、SA、scaffold、距离 | 达阈值，或可靠负结果改变下一轮候选 |
| 02 主动学习 | 同一 downstream 任务与预算 | 来源启发的单一机制改动 | 冻结业务指标与 guardrail | matched comparison 显示改善 |
| 03 自进化 | 指定历史 Job 与当前源码哈希 | 单一最小可回滚补丁 | 复现测试、回归、fresh process、原场景重放 | 真实缺陷从红到绿且生产重放通过 |

所有运行须产生：Job、Flow、Event Ledger、Event Run Log、Commitment、机器评价、Settlement、消息对象、渠道 ACK、报告 manifest。02/03 若未授权生产修改，可在隔离环境完成比较，但结论必须标为 `production_effective=false`。

动态迭代由 LLM 提议下一轮问题和候选，确定性控制器检查剩余预算、候选新颖性、证据充分度和失败条件。停止原因只允许：目标达到、预算耗尽、连续无新候选、硬门失败、需要人工权限。
