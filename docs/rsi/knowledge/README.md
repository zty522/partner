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

- 文件命名：`<id>.md`；front matter 含 `id/title/tags/source/evaluation/version/updated_at`；
- `index.json` 是机器索引（id/title/tags/source/version/path），由发布流程 append；
- 每条知识必须有来源与验证方式；冲突时保留双方并标注，不静默覆盖；
- 本目录**不接受**自进化直接写文件，只能通过 `research.knowledge_publish`。

## 发布门禁（G8）

实现：`partner/knowledge/rsi_knowledge.py`（唯一写入口）+ Event
`research.knowledge_publish` / `research.knowledge_search`。

校验规则：

- `id`：`^[a-z][a-z0-9_.-]{2,63}$`；`title` 4–200 字；`content` 20–20000 字；
- `tags` 至少 1 个；`source` 与 `evaluation` 必填（URL / docs 引用 / benchmark / 测试）；
- 敏感模式拒绝：私有绝对路径、API key/password、私钥、常见 token 前缀；
- 版本单调：同 id 同版本同内容幂等；同版本改内容必须 `version+1`；旧版本拒绝；
- 发布写 `<id>.md` + 更新 `index.json`，同时在 workspace `state/knowledge/publish_log.jsonl`
  记 append-only 审计；写入用临时文件 + atomic replace。

候选示例：

```json
{"id": "kn_example", "title": "一条可复用经验", "content": "至少 20 字...",
 "tags": ["rsi"], "source": "docs/rsi/...", "evaluation": "tests/... 或 benchmark/task",
 "version": 1}
```

## 检索与上下文选择（G8）

- 程序 API：`RSIKnowledgeStore.search(query)` / Event `research.knowledge_search`；
- `partner.governance.context_selector` 自动把 `index.json` 条目合并为 L2 候选文档
  （id 前缀 `knowledge_`，path 指向 Markdown），按 tags 与 query 重叠排序，受上下文预算约束；
  `PARTNER_RSI_KNOWLEDGE=0` 可关闭；
- 知识条目**不进入** docs 契约 catalog（由独立 index 管理），但 check_docs 仍扫描其内容安全。

## 归档（G16 后续）

```bash
python -m partner.knowledge.rsi_knowledge --workspace <ws> --archive <id> --reason "原因"
```

- 唯一归档入口是 Event `research.knowledge_archive` / 上面的 CLI（等价于门禁调用）；
- 归档会删除 `<id>.md`、从 `index.json` 移除，并在 `archive.json` 保留**仅元数据**的墓碑
  （id/title/version/source/evaluation/archived_at/reason），不再公开正文；
- 归档后要恢复同一 id，必须发布**更高的 version**；墓碑记录 `restored_at/restored_version`；
- 归档写入 workspace `state/knowledge/publish_log.jsonl`（`event=archive`）；检索与上下文选择
  不再看到归档条目。

## 已发布条目

（暂无；`kn_research_fast_flow` 已归档，见 `archive.json`。）
