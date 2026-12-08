# Partner Expected Run v2

这是 Sprint 38 的人工设计基线，用于在改代码和真实运行前冻结“应该看起来怎样”。它不是实测证据，所有示例数值均明确标为设计样例。

2026-09-27 已完成实现和真实对照。设计基线本身保留不回写成“全部通过”；结果见 [Sprint 38 / Expected Run v2 逐条验收](../../reference_docs/results/sprint38_v2_acceptance_20260927.md)。当前结论为条件验收：通用动态闭环和两轮研究样本通过，文档示例中的同一 Job 四轮科学成功仍未证明。

v2 相比 v1 的三项根本变化：

1. 项目与自进化迭代次数由每轮 Settlement 后的 LLM 判断产生，再由确定性预算门审查；样例中的四轮是一次示例轨迹，不是固定协议。
2. 网页默认展示研究内容；Event/Flow、消息、产物和自进化位于独立审计标签。
3. PDF 是研究报告，运行图只放复现附录；网页和 PDF 中的运行图应由同一份真实 `graph.json` 生成。
4. Web 发起任务默认可同步至该实例唯一的已验证 QQ 会话；同一审查消息和同一 PDF 双渠道投递，QQ 以平台 ACK 为成功边界。

## 查看内容

| 文件 | 用途 |
|---|---|
| [EXPECTED_EFFECT_SPEC.md](EXPECTED_EFFECT_SPEC.md) | v2 完整预期效果和职责边界 |
| [expected_report.pdf](expected_report.pdf) | 研究内容优先的 PDF 样稿 |
| [expected_report_source.html](expected_report_source.html) | PDF 排版源文件 |
| [web/index.html](web/index.html) | 浅绿色研究报告网页样稿，含分离的审计标签 |
| [expected_message_log.md](expected_message_log.md) | 动态四轮示例的用户消息记录 |
| [expected_message_log.jsonl](expected_message_log.jsonl) | 机器可读消息记录 |
| [assets/dynamic_event_flow.png](assets/dynamic_event_flow.png) | 动态迭代 Event/Flow 示意图 |
| [assets/dynamic_event_flow.svg](assets/dynamic_event_flow.svg) | 可缩放流程图 |
| [assets/pdf_preview_montage.jpg](assets/pdf_preview_montage.jpg) | PDF 七页缩略预览 |
| [ACCEPTANCE_MATRIX.md](ACCEPTANCE_MATRIX.md) | 以后真实运行逐条对照表 |
| [acceptance_checklist.json](acceptance_checklist.json) | 机器验收合同 |
| [build_assets.py](build_assets.py) | 所有样例图的可复现生成脚本 |

本机预览：`http://127.0.0.1:8789/web/`；PDF：`http://127.0.0.1:8789/expected_report.pdf`。
