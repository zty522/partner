# Partner Expected Run v3

v3 把 01、02、03 三类任务从“流程跑完”提升为“产生可归因的实质进展”。它是 Sprint 39 的冻结 benchmark 合同，不是一次实测结果。

- 01：推进分子项目。每轮必须提出新的候选方法或新分子产物；负结果必须改变下一轮实验。
- 02：读取本地外部资料。来源需新颖、引文可核验，采用建议必须进入下游匹配实验。
- 03：从真实运行日志发现 Partner 自身机制问题，复现、隔离修复、匹配比较、生产验证。

入口文件：

- [完整预期](EXPECTED_EFFECT_SPEC_V3.md)
- [三链协议](THREE_CHAIN_PROTOCOL.md)
- [Sprint 39 实现](SPRINT39_IMPLEMENTATION.md)
- [机器检查表](acceptance_checklist.json)
- [消息样例](expected_message_log.md)
- [浅绿色网页样稿](web/index.html)
- [研究内容优先的 PDF 样稿](expected_report.pdf)
- [Event/Flow 图](assets/three_chain_event_flow.svg)
- [本次代码与探针验证](VALIDATION_20260928.md)

运行静态验收：`python benchmark/studies/expected_runs/v3/run_acceptance.py`。
