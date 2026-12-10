---
id: rsi_interface_research_quality
title: 研究回复质量流水线（检索 fan-out / claims / 引用门禁）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, research, quality, citations, synthesis, benchmark]
schema_ref: ""
max_chars: 14000
---

# 研究回复质量流水线

研究型回答（deep research / 综述）的失败模式：单源推论、无引用、模板句、内部过程泄漏。
本流水线把这些变成确定性检查，而不是依赖模型自觉。

## 组成（`partner/events/research/quality.py`，无 LLM）

1. **query fan-out**：`expand_queries()` 在主题词之外追加 risk/safety-audit/benchmark/
   reproduction/survey/limitations/held-out 等角度，最多 10 条；`source_retrieve`
   在计划查询 <6 条时自动展开（上限 8）。
2. **claims table**：`build_claims_table()` 从来源的 `deep_read.notes`（findings/transferable/
   method…）抽取主张，按 token 相似度聚类；`support_count>=2` 为强证据，反证/审计类单列，
   输出 `{sources, claims, strong_claims, weak_claims, counter_evidence_claims, coverage}`；
   同时写 `<work>/synthesis.json`。
3. **渲染**：`render_markdown()` 输出「检索说明 / 要点（带来源链接）/ 反证·审计」。
4. **引用/模板门禁**：`enforce_message()` 在 compose 与 delivery 两层执行：
   - 删除内部过程行（【阶段总结】、settlement_class、裁决差异说明、一句话总结模板）；
   - 正文链接 <3 时追加「来源」列表（最多 6 条）；
   - 正文未引述 claims 时追加「要点」并带来源链接；幂等。

## Event

`research.synthesize`（`synthesize_research`）：确定性 handler，输入 `flow_outputs` 中的
source_retrieve/source_read/read 来源，输出 claims table（无模型调用）。

## 评测

`benchmark/tasks/deep_research/synthesis_gate`：固定 fixtures 断言强/弱证据、反证、模板剥离、
来源数 ≥3；进 CI fast suite。

## 关于时延

研究请求与其它任务走同一条 flow 选择与执行路径，不存在“按关键词选短流程”或
“按 flow 类型跳过判断/压缩预算”的时延特例。回复质量门禁（claims/引用/模板）位于
compose 与 delivery，对任何 flow 一视同仁；e2e 时延取决于实际检索与模型调用，不做特例承诺。

## 研究轮时延（2026-12-10）

研究/文件任务不需要“时延特例”，但有三类真实浪费已修：

1. **检索范围**：请求点名工作区内已存在的证据路径（`papers/`、`external/`）且未要求外部/最新/网上
   内容时，`source_retrieve` 只使用本地来源，不再隐式发起外部检索；明确写“不要外部检索”也生效；
2. **重复规划**：单轮 research 的 round plan 直接复用入口决策的 plan（确定性、0 模型调用），
   不再跑第二次规划 LLM，也不会把项目笔记/自进化议题带进目标；
3. **无关笔记晋升**：研究/问答轮没有显式 note_ids 时跳过项目笔记晋升 LLM。

实测 agent_benchmark 8 题全量：partner 总耗时 734s→377s，论文阅读 305s→116s、证据缺失诚实失败 261s→69s，均保持 PASS（文件契约、
诚实失败、引用门禁不变）。剩余时间主要是 execute/reflect/critic 三个真模型调用；进一步下降需要
正式的 `research_brief` flow（见内部设计 0125），而不是按关键词切换 flow。

## 验收

- 同题回复：≥5 有效来源（来源侧通过 fan-out 与检索增强）、每条强证据 ≥2 来源、至少 1 条反证；
- 正文含 ≥3 个来源链接；无内部过程词/一句话总结模板；
- 单元测试与 benchmark fast suite 通过；实际时延以 e2e 记录为准（目标 ≤3min，受检索网络与模型影响）。
