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

## 复制

每个聊天气泡外部（气泡后）有一个复制按钮，只复制用户可见内容：

- 主回答 + 主要发现 + 来源链接；
- 不复制执行轨迹、内部事件名、产物清单等诊断/辅助内容；
- 结构化 presentation 优先，旧气泡回退到可见文本。

工作轨迹默认放在回复与产物之后折叠；轨迹 detail 不再直接暴露内部 event type，
只显示人类可读阶段标签，失败时说明详情在运行记录中。

## 工作气泡分层

1. 状态头：完成/失败、耗时、模型、事件数；
2. 主回答与主要发现；
3. 执行摘要：来源/产物/事件/失败阶段/是否核验；
4. 任务上下文（typed context blocks：目标/范围/证据/核验结论/下一步）；
5. 来源卡片与产物卡片（产物含生成时间、是否已验证）；
6. 折叠的过程轨迹；诊断模式可显示原始 event type。

运行中的阶段显示由 `human_phase()` 映射为“收集资料/执行分析/核验结论/整理回复”等
人类可读文案；侧栏会话显示进行中/已完成/未完成、产物数与耗时。

检索侧已有 provider seam（`partner/adapters/search_providers.py`）：
`SearchProvider` / `ProviderReceipt` / readiness / choose，并把 arXiv/OpenAlex/Crossref
的统计映射成统一 provider receipts；后续把各 provider 实际实现迁入该 seam。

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
