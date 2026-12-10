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

## 研究快路径（G5 时延修复）

纯研究/综述请求（`research_fast_request`）在提交时确定性选择 9 节点 `research_explain` flow，
而不是 29 节点 `project_iteration`；同时：

- `cycle.input_eligibility` 在 research fast 下确定性通过（不调用模型，省 30–120s）；
- `source_retrieve` 的 fan-out 上限 5、deep-read 1 源/1 段/20s 预算；
- 未请求 PDF 时 `report_pdf → pdf_render → send_pdf` 确定性 skipped（不生成/不交付 PDF）；
- `research_explain.synthesize` 在 fast 模式下缩小来源正文预算。

实测（同题 e2e `job_acfef9733c5c47a1`）：**132.6 秒**（2 分 12 秒），气泡含 4 个来源链接、
无内部模板/重复要点；此前为 8–10 分钟。

## 验收

- 同题 e2e ≤3 分钟（实测 2 分 12 秒）；
- 同题回复：≥5 有效来源（来源侧通过 fan-out 与检索增强）、每条强证据 ≥2 来源、至少 1 条反证；
- 正文含 ≥3 个来源链接；无内部过程词/一句话总结模板；
- 单元测试与 benchmark fast suite 通过；实际时延以 e2e 记录为准（目标 ≤3min，受检索网络与模型影响）。
