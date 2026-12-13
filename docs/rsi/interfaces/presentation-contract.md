---
id: rsi_interface_presentation_contract
title: 用户呈现契约：正文优先、证据卡片、附件附录
tier: L2
authority: canonical
updated_at: 2026-12-13
owner: partner
tags: [rsi, web, presentation, reply, sources, artifacts]
schema_ref: ""
max_chars: 10000
---

# 用户呈现契约：正文优先、证据卡片、附件附录

## 原则

用户看到的“回复”不再是一个被反复截断的字符串，而是结构化呈现：

```text
answer       完整主回答（无用户可见长度上限）
findings     主要发现/要点（从回复中结构化提取）
sources      来源卡片（标题/URL/摘要/日期）
artifacts    交付产物（辅助）
trace        执行轨迹（默认折叠）
```

- **answer 不设用户可见上限，也不在 composition/persistence/API 层截断**；
- critic 只做事实审查，不用“简洁/句数/400 字”规则压缩研究汇报；
- 附件是附录；只有用户明确要求时才把某种文件提升为主要产物；
- 来源以卡片呈现，不要求用户从长 Markdown 的 `## 来源` 列表里自己找。

## 实现

- `partner/web/turn.py::_work_presentation` 提取 answer/findings/sources/artifacts；
- `work_result`、finalize、continuation 投影都把 `presentation` 写入气泡 extra；
- 前端 `WorkBubble` 渲染主要发现、来源卡片、交付产物和折叠轨迹；
- `WebSearch`/来源结果保留结构化 metadata，UI 不解析自然语言。

## DSH 参考

DeepSeek Harness 的 `dsh-tool-web` 把工具结果和 UI 展示分开：
`presentationMeta` 携带结构化来源；Chat 始终显示 Assistant 回复，过程可折叠；
Trajectory 单独承载轨迹；deliverables 在 turn 尾部显示文件卡片。本契约采用同一分解。

## 检索

- `source_retrieve` 增加 Crossref 兜底（arXiv/OpenAlex 为空或结果过薄时）；
- 外部 provider 不可用/限流时保留结构化错误与统计，不静默当作“0 结果”；
- 提供方返回真实摘要但 landing page 抓取失败时，保存 `metadata_only=true` 的摘要来源
  （明确标记，不冒充全文），避免 execute 用模拟候选替代真实文献；
- 后续把 arXiv/OpenAlex/Crossref/PubMed 收敛为统一 `SearchProvider` seam，并参考 DSH 的
  provider readiness / structured error / 多查询合并设计。
