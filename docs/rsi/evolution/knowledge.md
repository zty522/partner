---
id: rsi_knowledge_protocol
title: 知识发布协议
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, knowledge, publish, memory]
schema_ref: ""
max_chars: 40000
---

# 知识发布

自进化产出的经验/模式/教训，只有通过 `knowledge.publish` Event 才能进入公开知识库：

1. 候选知识条目：`docs/rsi/knowledge/<id>.md` + front matter（id/title/tags/source/eval/version）；
2. 独立 critic 审查（事实/来源/可复用性/是否与现有知识冲突）；
3. 门禁：来源可回读、无敏感数据、无重复/矛盾（或显式标注更新）；
4. 门禁通过后由 flow 落盘并 append `knowledge/index.json`；记录 publish 事件与版本；
5. `charter`/`interfaces`/`adr` 不接受自动写入。

知识必须可被下一轮检索（context_selector/knowledge search），否则算失败。
