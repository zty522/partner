---
id: rsi_evolution_source_admissibility
title: 来源相关性硬门禁（execute 前）
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, research, retrieval, relevance, gate]
schema_ref: ""
max_chars: 9000
---

# 来源相关性硬门禁（execute 前）

研究/项目轮的一个失败模式是：检索到离题来源后，execute 仍基于它们生成候选，
直到 verify 才发现“来源 off-topic + 候选含模拟值”，浪费一轮并给用户错误结论。

## 机制

`active_learning.source_retrieve` 在抓取前/后、交给 execute 前增加通用相关性门禁：

- 取查询/项目上下文（request + `intent_contract.attachment_excerpt` + query_texts）中的
  **拉丁词项**；没有拉丁词项时跳过门禁（避免中英跨语言误杀）；
- 对非用户显式 URL 的 paper 来源，检查标题/摘要/搜索标题是否至少命中一个词项；
- 全部离题时返回 `admissibility=FAIL` 与 rejected 来源，不再把这些来源交给 execute；
- 用户显式指定 URL 永远保留；无标题/摘要的来源也保留（无法判断）。
- 统计 `off_topic_filtered` 写入检索回执。

## 中文项目 scope -> 英文检索词

当请求/附件 scope 是中文、没有可用英文查询词时，`source_retrieve` 会用当前 adapter
把项目 scope 转成最多 4 条英文 arXiv 查询（通用提示词，无领域词典），再用这些查询检索；
这样可避免直接用中文请求检索到完全离题的英文论文（实测：金融尾部风险 GP 论文混入
超声/生物力学调研）。

续跑 Job 的 request 会列出上一轮证据路径；检索查询提取必须过滤 `*.json/*.csv`、URL、
`job_/flow_/artifact_` 等文件型 token，以及 job id/hash（如 `f7eaacc0b28441d`），否则会把
证据路径当论文检索词。没有附件摘要时，中文 request 本身仍可作为项目 scope 生成英文查询。
续跑 `intent_contract` 也必须携带 `attachment_excerpt`，让 source_retrieve 不依赖 request 文本。

注意：Event 输入里的 `intent_contract` 可能被大 payload 截断为 `{ref, truncated}`；
检索节点必须先用 `intent_contract_of(params)` 解析完整契约，再从
`attachment_excerpt`/`original_request` 取项目 scope，否则会退化成中文请求检索。

## 设计约束

- 不是按任务/主题硬编码：词项来自当前请求、附件摘要与查询，不出现固定领域白名单；
- 不是“只丢弃就完事”：返回明确 FAIL 与原因，后续可重查或让用户确认范围；
- 中文-only 门禁不拒绝英文论文，避免跨语言假阴性；后续可加入翻译/embedding 评分。

## 测试

`tests/test_continuation_context.py` 覆盖：离题来源被拒、用户 URL 保留、
中文-only 门禁不误杀。
