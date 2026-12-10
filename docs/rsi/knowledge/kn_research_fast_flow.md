---
id: kn_research_fast_flow
title: RSI 经验：研究请求优先 9 节点快路径
tags: ["rsi", "research", "latency", "fast-flow", "flow"]
source: "docs/rsi/interfaces/research_quality.md#研究快路径（g5-时延修复）"
evaluation: "同题 e2e 2026-12-10：132.6s、4 个来源链接；tests/test_research_fast_path.py"
version: 1
updated_at: 2026-12-10T10:12:11+00:00
---

# RSI 经验：研究请求优先 9 节点快路径

纯研究/综述请求不进入 29 节点 project_iteration，而是由确定性判定选择 9 节点 research_explain：input_resolve → input_eligibility（fast 模式确定性通过）→ recall/notes_recall → source_retrieve（fan-out 5、deep-read 1 源/1 段/20s）→ synthesize → send；未请求 PDF 时 report_pdf/render/send_pdf 确定性跳过。

效果：同题 e2e 从 8–10 分钟降到 2 分 12 秒，气泡保留 4 个来源链接且无内部模板；代价是本地 corpus 不参与 eligibility、来源正文预算更小，深度长报告场景仍应显式要求 PDF。
