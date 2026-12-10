---
id: rsi_knowledge_index_doc
title: RSI 知识库
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, knowledge, memory]
schema_ref: ""
max_chars: 40000
---

# RSI 知识库

存放经门禁发布的可复用知识：模式、失败教训、外部学习结论、benchmark 观察。

- 文件命名：`<id>.md`；front matter 含 `id/title/tags/source/eval/version/updated_at`；
- `index.json` 是机器索引（id/title/tags/source/version），由发布流程 append；
- 每条知识必须有来源与验证方式；冲突时保留双方并标注，不静默覆盖；
- 本目录**不接受**自进化直接写文件，只能通过 `knowledge.publish`。

当前为空（G8 接入发布流程后开始积累）。
