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

## 设计约束

- 不是按任务/主题硬编码：词项来自当前请求、附件摘要与查询，不出现固定领域白名单；
- 不是“只丢弃就完事”：返回明确 FAIL 与原因，后续可重查或让用户确认范围；
- 中文-only 门禁不拒绝英文论文，避免跨语言假阴性；后续可加入翻译/embedding 评分。

## 测试

`tests/test_continuation_context.py` 覆盖：离题来源被拒、用户 URL 保留、
中文-only 门禁不误杀。
