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

## 候选类型 vs 应用策略

`docs` 是“候选机制”类型；**是否可以自动应用由目标可见性策略决定**，不是由候选类继承决定：
- `apply_policy(target)`：`docs-local/**` → `auto`；`docs/rsi/**` → `approval`；
- 两类都走同一 diff/privacy/build 校验；public 只是在 apply 阶段强制审批。
因此“public docs 候选是 docs 候选子类”与“public 不自动应用”不矛盾：子类复用生成/校验，
应用策略是独立的策略层。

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

## 生成/应用闭环（1.3.26）

`docs_proposal.py` 把 docs 变更提案变成真实补丁：

1. 模型只写一段 JSON（title/body），不写 diff；
2. 系统把它追加到目标文档，用 `difflib` 生成 unified diff；
3. `validate_docs_patch()` 在隔离源码树中跑 build/check；
4. 公共 docs 需要显式审批，本地 docs 可自动应用；应用可选 commit；
5. 过程写 `change/docs_proposed` / `change/docs_applied` hash-linked 事件。

CLI：

```bash
python tools/docs_evolve_once.py --signal "文档里需要说明 canary 失败回执在哪里看"   --target docs/rsi/evolution/flow-canary.md --apply --approve --commit
```

## 与“用户使用中更新 docs”的关系

用户反馈/需求先进入受治理信号层，由变更路由器判定为 docs 候选；docs 候选通过上述
构建/隐私/质量门禁后，按风险等级应用（公共 docs 默认需要审批，本地 docs 可自动应用并
留 hash-linked 证据）。
