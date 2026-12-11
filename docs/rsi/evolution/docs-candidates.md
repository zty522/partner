---
id: rsi_evolution_docs_candidates
title: Docs 候选（用户需求驱动的文档更新）
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, evolution, docs, candidate, gate]
schema_ref: ""
max_chars: 9000
---

# Docs 候选（用户需求驱动的文档更新）

Docs 更新与代码/flow 一样走候选与门禁，不直接改文件。

## 路径与隐私

- 公共文档：`docs/rsi/**`；本地文档：`docs-local/**`；
- 其它路径直接拒绝；
- 补丁新增行禁止绝对私有路径、访问令牌、私密 pattern 文件引用等。

## 验证

`validate_docs_patch()`：

1. 只允许 docs 路径；
2. 隐私/秘密模式检查；
3. 在隔离源码树中应用补丁（优先 git worktree；旧 git/无 worktree 时用
   `git archive HEAD | tar -x` + GNU patch），运行：
   - `tools/build_docs_catalog.py`（front matter/catalog 一致性）；
   - `scripts/check_docs.py`（链接、大小、secret、catalog 过期）；
4. 失败即拒绝，不进入应用。

## Freshness

`docs_freshness_gate()` 检查行为变更（events/application/flows/web）是否带 docs 更新；
用于 feature/flow 复合候选的附加门禁（当前为 advisory，后续接入 composite）。

## 与“用户使用中更新 docs”的关系

用户反馈/需求先进入受治理信号层，由变更路由器判定为 docs 候选；docs 候选通过上述
构建/隐私/质量门禁后，按风险等级应用（公共 docs 默认需要审批，本地 docs 可自动应用并
留 hash-linked 证据）。
