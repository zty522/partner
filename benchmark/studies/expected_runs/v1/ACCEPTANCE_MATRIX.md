# 完整运行验收矩阵 v1

每次测试必须生成一份副本并填写 Actual、Evidence、Result。`P0` 任一失败即不能宣称完整通过；`P1` 失败可完成运行，但必须显示在首屏和最终报告。

| ID | 优先级 | 预期 | 确定性指标/阈值 | 证据来源 |
| --- | --- | --- | --- | --- |
| IN-01 | P0 | 原始消息完整保存 | 原文 hash 可重算 | intake Event |
| IN-02 | P0 | 意图合同覆盖目标、约束、成功/失败、预算 | 结构字段完整 | contract + critic |
| FL-01 | P0 | Flow 在执行前冻结 | commitment hash 早于首个 action | Commitment |
| FL-02 | P0 | 所有执行步骤都是已注册 Event | unknown Event=0 | catalog/compiler |
| FL-03 | P0 | 根 completed 不掩盖必需失败 | required failed nodes=0 | Job/Flow ledger |
| PR-01 | P0 | baseline/candidate 使用同一数据和 split | dataset/split hash 相同 | round receipts |
| PR-02 | P0 | 仅允许预声明差异 | unexpected diff=0 | parity evaluator |
| PR-03 | P0 | 逐样本预测可配对 | ID 集合和 y_true 完全一致 | predictions |
| PR-04 | P0 | 无靶点/组泄漏 | overlap=0 | leakage evaluator |
| PR-05 | P1 | 达到冻结预期 | effect≥0.03 且 CI 下界>0 | settlement |
| AL-01 | P0 | 来源真实可追溯 | URL/version/hash/receipt 完整 | source ledger |
| AL-02 | P0 | handoff 被下游实际消费 | plan/command/config 引用 handoff hash | downstream settlement |
| AL-03 | P1 | 学习因果贡献被隔离 | 三臂：consume 优于 learned-not-consumed | causal benchmark |
| BM-01 | P0 | 消息中 benchmark 标志触发子 Flow | 冻结计划包含 benchmark | root commitment |
| BM-02 | P0 | 协议先于结果冻结 | protocol timestamp < arm execute | manifest |
| BM-03 | P0 | subject 看不到隐藏评价 | leakage checks 全通过 | isolation receipt |
| BM-04 | P0 | arm 仅含声明差异 | unexpected diff=0 | parity evaluator |
| BM-05 | P0 | 结果含效应、CI、重复与硬门 | 字段完整且可重算 | benchmark settlement |
| SE-01 | P0 | 自进化只修 Partner 机制 | target files 位于 Partner，评价器非项目 RMSE | audit/gate |
| SE-02 | P0 | baseline/candidate 匹配 | 测试、环境、预算一致 | evolution comparison |
| SE-03 | P0 | promoted 必须生产验证 | apply+reload+verify+rollback state | evolution record |
| MS-01 | P0 | 消息由 compose/critic/send Event 产生 | 每条可追溯三个 Event | run log |
| MS-02 | P1 | standard 消息不过载 | 正常 8–15 条 | channel receipts |
| MS-03 | P0 | 消息说明结果和下一步 | 结构规则通过，事实引用存在 | message critic |
| RP-01 | P0 | 报告回答研究问题 | 必需章节完整 | report critic |
| RP-02 | P0 | 图来自真实测量 | figure source hash 可追溯 | figure manifest |
| RP-03 | P0 | PDF 可读 | 1–12页、≥500字符、≥1图、0布局错误 | PDF review |
| RP-04 | P0 | Web/QQ 是同一 PDF | artifact SHA=QQ ACK SHA | delivery settlement |
| WB-01 | P0 | 网页首屏显示效果而非只显示状态 | conclusion/metric/CI/guardrail 可见 | Web projection |
| WB-02 | P0 | 可下钻到 Event 输入输出 | 每个业务 Event 可打开 | Event Inspector |
| DL-01 | P0 | Web 与 QQ 均有真实回执 | web visible + QQ platform ACK | delivery receipts |
| LG-01 | P1 | 日志有界且可检索 | ≤25 MB；不全量扫描历史 JSON | run log/index |
| AC-01 | P0 | 终态由确定性验收器裁决 | P0 failed=0 | acceptance JSON |

## 预期 benchmark 示例结果

以下仅为报告格式示例，不是未来测试结果：

| Arm | Feature/Learning | RMSE | Valid | Guardrail |
| --- | --- | ---: | --- | --- |
| baseline | x1，无 handoff 消费 | 0.6112 | yes | pass |
| candidate | x1+x2，消费 handoff | 0.5481 | yes | pass |

Effect=`0.0632`，超过冻结阈值 `0.03`。正式结算还必须报告 95% CI；若 CI 跨过 0，则即使点估计改善也不能 confirmed。
