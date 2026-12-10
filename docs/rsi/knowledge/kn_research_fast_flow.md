---
id: kn_research_fast_flow
title: RSI 经验：研究时延不能靠流程特例换取
tags: ["rsi", "research", "latency", "lesson", "flow"]
source: "docs/rsi/interfaces/research_quality.md#关于时延"
evaluation: "评审反馈 2026-12-10；移除 flow_hint 特例后全量 CI 与 e2e 复核"
version: 2
updated_at: 2026-12-10T11:45:04+00:00
---

# RSI 经验：研究时延不能靠流程特例换取

G5 曾用确定性关键词判定把纯研究请求切到 9 节点 research_explain，并在 handler 里加 flow_hint 专用分支（eligibility 直接通过、fan-out/deep-read 预算收紧、未请求 PDF 时跳过渲染），把同题 e2e 从 8–10 分钟降到 2 分 12 秒。

2026-12-10 评审结论：这种为时延引入的特例不可接受。已移除 flow_hint 路由与所有 research_explain 专用快速分支，研究请求回到统一 flow 选择与执行路径；质量门禁（claims/引用/模板）位于 compose/delivery，对任何 flow 一致。时延优化应来自架构（真实的专用 flow/并行/预算），而不是在共享 handler 里埋按 flow 类型跳过的分支。
