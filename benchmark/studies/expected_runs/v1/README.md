# Partner 预期运行基线包 v1

状态：`design_reference`  
版本：`1.1.0`  
日期：`2026-09-27`

这个目录定义 Partner 一次完整运行**应该呈现的效果**。它是以后每次真实测试的固定对照，不是某次运行成功的证明。

| 文件 | 用途 |
| --- | --- |
| [EXPECTED_EFFECT_SPEC.md](EXPECTED_EFFECT_SPEC.md) | 产品、Event/Flow、迭代、主动学习、自进化、benchmark、消息、报告的完整预期 |
| [ACCEPTANCE_MATRIX.md](ACCEPTANCE_MATRIX.md) | 每次测试逐条打勾的验收矩阵、指标和失败条件 |
| [expected_message_log.md](expected_message_log.md) | standard 模式人工编写的标准消息日志 |
| [expected_message_log.jsonl](expected_message_log.jsonl) | 同一消息日志的机器可读版本 |
| [expected_report.pdf](expected_report.pdf) | 人工设计的最终 PDF 报告样例 |
| [expected_report_source.html](expected_report_source.html) | PDF 的人工排版源文件 |
| [web/index.html](web/index.html) | 独立网页报告设计稿，可直接用浏览器打开 |
| [assets/complete_event_flow.png](assets/complete_event_flow.png) | 完整 Event/Flow 运行图（PNG） |
| [assets/complete_event_flow.svg](assets/complete_event_flow.svg) | 完整 Event/Flow 运行图（矢量 SVG） |
| [build_event_flow_figure.py](build_event_flow_figure.py) | Event/Flow 图的可复现生成源码 |
| [assets/pdf_preview_montage.jpg](assets/pdf_preview_montage.jpg) | 新版 PDF 七页缩略预览 |
| [acceptance_checklist.json](acceptance_checklist.json) | 可供未来验收器读取的冻结检查项 |

样例中的项目数值采用 v17 已有真实测量作为版式示例：baseline RMSE `0.6112`、candidate RMSE `0.5481`。这些数值只用来展示报告应该怎样表达；本目录本身不构成对下一次运行的证据。

本机预览地址：`http://127.0.0.1:8788/web/`；PDF 为 `http://127.0.0.1:8788/expected_report.pdf`。
